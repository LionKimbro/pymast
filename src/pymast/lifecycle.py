"""The core registry, convergent lifecycle, and stack transport."""

from collections import deque
from collections.abc import Mapping
from graphlib import TopologicalSorter
import re
from threading import Condition, Thread, local

from .mobile_stack import top_frame, validate_stack


DOWN = "DOWN"
RISING = "RISING"
UP = "UP"
FALLING = "FALLING"

# The condition guards the shared facts, both inboxes, and lost-and-found.
_lifecycle = Condition()
_execution = local()
g = {
    "phase": "unconfigured",
    "system_should_be_up": False,
    "failure": None,
    "wake_tk": None,
}
_machine_types = {}
_machines = {}
_lost_stacks = deque()


def configure_system(declarations: Mapping[str, Mapping]) -> None:
    """Install machine type declarations for the next run."""
    machine_types = _build_machine_types_from_declarations(declarations)
    machines = {
        name.lower(): _create_machine_record(machine_type, name.lower())
        for name, machine_type in machine_types.items()
        if machine_type["kind"] == "singleton"
    }
    with _lifecycle:
        if g["phase"] in ("running", "closing"):
            raise RuntimeError("Cannot configure a running PyMaST system.")
        _machine_types.clear()
        _machine_types.update(machine_types)
        _machines.clear()
        _machines.update(machines)
        _lost_stacks.clear()
        g.update(phase="configured", system_should_be_up=False, failure=None)


def set_desired_state(should_be_up: bool) -> bool:
    """Request a direction and return whether the running system accepted it."""
    if not isinstance(should_be_up, bool):
        raise TypeError("The desired direction must be a bool.")
    with _lifecycle:
        if g["phase"] != "running" or g["failure"] is not None:
            return False
        g["system_should_be_up"] = should_be_up
        _signal_lifecycle_change()
        return True


def get_lifecycle() -> dict:
    """Return a detached snapshot of the shared lifecycle facts."""
    with _lifecycle:
        return {
            "phase": g["phase"],
            "system_should_be_up": g["system_should_be_up"],
            "machines": {
                _machine_key(machine): {
                    "type": machine["type"]["name"],
                    "address": machine["address"],
                    "state": machine["state"],
                    "providers": machine["type"]["providers"],
                    "busy": machine["busy"],
                    "retiring": machine["retiring"],
                }
                for machine in _machines.values()
            },
        }


def get_machine_address() -> str:
    """Return the calling machine's instance address from one of its hooks."""
    address = getattr(_execution, "machine", None)
    if address is None:
        raise RuntimeError("The machine address is only available from a machine hook.")
    return address


def set_machine_busy(busy: bool) -> None:
    """Set the calling machine's hold on UP for application-owned work."""
    if not isinstance(busy, bool):
        raise TypeError("Machine busy state must be a bool.")
    address = get_machine_address()
    with _lifecycle:
        machine = _machines[address]
        if busy and machine["state"] != UP:
            raise RuntimeError("A machine must be UP to take a hold.")
        machine["busy"] = busy
        _signal_lifecycle_change()


def request_machine_retirement() -> None:
    """Ask the calling instance to finish its work and retire."""
    address = get_machine_address()
    with _lifecycle:
        machine = _machines[address]
        if machine["type"]["kind"] != "instance-based":
            raise RuntimeError("Only instance-based machines can request retirement.")
        machine["retiring"] = True
        _signal_lifecycle_change()


def submit_stack(stack: dict, flags: list[str] | None = None) -> bool:
    """Transfer a well-formed stack on acceptance. A decline leaves it with the caller."""
    if flags is None:
        flags = []
    if not isinstance(flags, list) or any(flag not in ("priority", "settlement") for flag in flags):
        raise ValueError("Stack flags are 'priority' and 'settlement'.")
    if stack is not None and getattr(_execution, "handling", None) is stack:
        raise ValueError("Arrange the current stack's continuation and return from dispatch.")
    validate_stack(stack)
    with _lifecycle:
        return _deliver_stack(stack, flags)


def take_lost_stack() -> dict | None:
    """Take one undelivered or interrupted admitted stack, if available."""
    with _lifecycle:
        if _lost_stacks:
            return _lost_stacks.popleft()
    return None


def run_system() -> None:
    """Run the worker-only system until final close or failure."""
    _begin_run()
    failure = _run_core()
    if failure is not None:
        raise RuntimeError("PyMaST stopped after a lifecycle failure.") from failure


def _begin_run(wake_tk=None):
    with _lifecycle:
        if g["phase"] != "configured":
            raise RuntimeError("Configure PyMaST before starting a new run.")
        if ("tkinter" in _machines) != (wake_tk is not None):
            raise RuntimeError("Use run_tk with a TKINTER declaration, or run_system for workers.")
        g.update(phase="running", system_should_be_up=True, wake_tk=wake_tk)
        _signal_lifecycle_change()


def _run_core():
    try:
        while action := _wait_for_next_host_lifecycle_action():
            machine, thread_to_join = action
            if thread_to_join is None:
                thread = Thread(
                    target=_handle_when_worker_thread_starts,
                    args=(machine,),
                    name=f"PyMaST-{_machine_key(machine)}",
                )
                thread.start()
                with _lifecycle:
                    machine["thread"] = thread
            else:
                thread_to_join.join()
                with _lifecycle:
                    machine["thread"] = None
                    if machine["type"]["kind"] == "instance-based":
                        del _machines[machine["address"]]
                        _signal_lifecycle_change()
        return None
    except BaseException as error:
        _record_failure(error)

    return _join_workers_after_fatal_failure()


def _build_machine_types_from_declarations(declarations):
    machine_types = {}
    for name, declaration in declarations.items():
        if not isinstance(name, str) or re.fullmatch(r"[A-Z][A-Z0-9-]*", name) is None:
            raise ValueError(f"Invalid machine type name: {name!r}")
        if name == "CORE":
            raise ValueError("CORE is reserved for the runtime.")
        unknown_fields = declaration.keys() - {"kind", "providers", "setup", "dispatch", "teardown"}
        if unknown_fields:
            raise ValueError(f"Unknown declaration fields for {name}: {unknown_fields!r}")
        kind = declaration.get("kind", "singleton")
        if kind not in ("singleton", "instance-based"):
            raise ValueError(f"Invalid machine kind for {name}: {kind!r}")
        if name == "TKINTER" and kind != "singleton":
            raise ValueError("TKINTER must be a singleton.")
        providers = declaration.get("providers", ())
        if isinstance(providers, str):
            raise TypeError(f"{name} providers must be a collection of type names.")
        hooks = {key: declaration.get(key) for key in ("setup", "dispatch", "teardown")}
        if any(hook is not None and not callable(hook) for hook in hooks.values()):
            raise TypeError(f"{name} setup, dispatch, and teardown must be callable.")
        machine_types[name] = {
            "name": name,
            "kind": kind,
            "providers": tuple(providers),
            "next_instance": 1,
            **hooks,
        }

    dependencies = {name: machine_type["providers"] for name, machine_type in machine_types.items()}
    for name, providers in dependencies.items():
        for provider in providers:
            if provider not in machine_types:
                raise ValueError(f"{name} declares an unknown provider: {provider!r}")
            if machine_types[provider]["kind"] != "singleton":
                raise ValueError(f"{name} provider {provider} must be a singleton.")
    TopologicalSorter(dependencies).prepare()
    return machine_types


def _create_machine_record(machine_type, address):
    return {
        "type": machine_type,
        "address": address,
        "state": DOWN,
        "thread": None,
        "busy": False,
        "retiring": False,
        "priority": deque(),
        "normal": deque(),
    }


def _machine_key(machine):
    # Keep singleton snapshot keys and worker thread names stable.
    if machine["type"]["kind"] == "singleton":
        return machine["type"]["name"]
    return machine["address"]


def _signal_lifecycle_change():
    # Publishers hold the condition and signal after changing the facts.
    _lifecycle.notify_all()
    if g["wake_tk"] is not None:
        g["wake_tk"].set()


def _deliver_stack(stack, flags):
    # Fresh admission and mailbox insertion share the lifecycle mutex.
    if g["phase"] != "running" or g["failure"] is not None:
        return False
    settlement = "settlement" in flags
    if not g["system_should_be_up"] and not settlement:
        return False
    frame = top_frame(stack)
    machine_type = _machine_types.get(frame["TARGET-MACHINE"])
    if machine_type is None or machine_type["dispatch"] is None:
        return False
    address = frame["TARGET-INSTANCE"]
    if address is None and machine_type["kind"] == "instance-based":
        if not _are_providers_up(machine_type):
            return False
        machine = _reserve_new_instance(machine_type)
        frame["TARGET-INSTANCE"] = machine["address"]
    else:
        machine = _machines.get(address if address is not None else machine_type["name"].lower())
        if machine is None or machine["type"] is not machine_type or machine["state"] != UP:
            return False
        if machine["retiring"] and not settlement:
            return False
    inbox = "priority" if "priority" in flags else "normal"
    machine[inbox].append(stack)
    _signal_lifecycle_change()
    return True


def _are_providers_up(machine_type):
    return all(_machines[provider.lower()]["state"] == UP for provider in machine_type["providers"])


def _reserve_new_instance(machine_type):
    # The caller holds the lifecycle mutex and has checked provider availability.
    prefix = machine_type["name"].lower()
    number = machine_type["next_instance"]
    while f"{prefix}-{number}" in _machines:
        number += 1
    address = f"{prefix}-{number}"
    machine_type["next_instance"] = number + 1
    machine = _create_machine_record(machine_type, address)
    machine["state"] = RISING
    _machines[address] = machine
    return machine


def _wait_for_next_host_lifecycle_action():
    with _lifecycle:
        while g["failure"] is None:
            for machine in _machines.values():
                state = machine["state"]
                machine_type = machine["type"]
                if state == DOWN:
                    if machine["thread"] is not None:
                        return machine, machine["thread"]
                    if (
                        machine_type["kind"] == "singleton"
                        and g["system_should_be_up"]
                        and _are_providers_up(machine_type)
                    ):
                        machine["state"] = RISING
                        state = RISING
                        if machine_type["name"] == "TKINTER":
                            _signal_lifecycle_change()
                if state == RISING and machine["thread"] is None and machine_type["name"] != "TKINTER":
                    return machine, None

            if not g["system_should_be_up"] and all(
                machine["state"] == DOWN for machine in _machines.values()
            ):
                _commit_core_close()
                return None
            _lifecycle.wait()
        raise g["failure"]


def _handle_when_worker_thread_starts(machine):
    try:
        while True:
            with _lifecycle:
                action = _take_machine_action(machine)
                while action is None and g["failure"] is None:
                    _lifecycle.wait()
                    action = _take_machine_action(machine)
                if action is None:
                    return
            _execute_machine_action(machine, action)
            if action[0] == "teardown":
                return
            # A dispatch can transfer its packet before the next wait.
            del action
    except BaseException as error:
        _record_failure(error)


def _take_machine_action(machine):
    # The owner calls under the condition, and executes the action outside it.
    if g["failure"] is not None:
        return None
    if machine["state"] == RISING:
        return "setup", None
    if machine["state"] != UP:
        return None
    if machine["priority"]:
        return "dispatch", machine["priority"].popleft()
    if machine["normal"]:
        return "dispatch", machine["normal"].popleft()
    if not machine["busy"] and _may_machine_begin_teardown(machine):
        machine["state"] = FALLING
        return "teardown", None
    return None


def _may_machine_begin_teardown(machine):
    machine_type = machine["type"]
    if machine_type["kind"] == "instance-based":
        return machine["retiring"] or not g["system_should_be_up"]
    if g["system_should_be_up"]:
        return False
    return all(
        dependent["state"] == DOWN or machine_type["name"] not in dependent["type"]["providers"]
        for dependent in _machines.values()
    )


def _execute_machine_action(machine, action):
    stage, stack = action
    _execution.machine = machine["address"]
    try:
        if stage == "dispatch":
            _dispatch_stack(machine, stack)
        else:
            hook = machine["type"][stage]
            if hook is not None:
                hook()
            _publish_state(machine, UP if stage == "setup" else DOWN)
    finally:
        del _execution.machine


def _dispatch_stack(machine, stack):
    _execution.handling = stack
    try:
        machine["type"]["dispatch"](stack)
        if not stack["STACK"]:
            return
        validate_stack(stack)
        with _lifecycle:
            if _deliver_stack(stack, ["settlement"]):
                return
            frame = top_frame(stack)
            raise RuntimeError(
                f"Cannot deliver admitted continuation to "
                f"{frame['TARGET-MACHINE']}/{frame['OPERATION']}."
            )
    except BaseException:
        with _lifecycle:
            _lost_stacks.append(stack)
        raise
    finally:
        del _execution.handling


def _publish_state(machine, state):
    with _lifecycle:
        machine["state"] = state
        _signal_lifecycle_change()


def _run_tk_batch(limit):
    """Give the main-thread machine at most limit actions on this Tk turn."""
    with _lifecycle:
        machine = _machines["tkinter"]
    for _ in range(limit):
        with _lifecycle:
            action = _take_machine_action(machine)
        if action is None:
            return False
        _execute_machine_action(machine, action)
        del action
    return True


def _is_tk_run_closing():
    with _lifecycle:
        return g["phase"] == "closing"


def _finish_tk_run():
    with _lifecycle:
        failure = g["failure"]
        g.update(phase="closed", wake_tk=None)
        return failure


def _record_failure(error):
    with _lifecycle:
        if g["failure"] is None:
            g["failure"] = error
        _signal_lifecycle_change()


def _join_workers_after_fatal_failure():
    for machine in _machines.values():
        thread = machine["thread"]
        if thread is not None:
            thread.join()
            with _lifecycle:
                machine["thread"] = None
    with _lifecycle:
        failure = g["failure"]
        for machine in _machines.values():
            _lost_stacks.extend(machine["priority"])
            _lost_stacks.extend(machine["normal"])
            machine["priority"].clear()
            machine["normal"].clear()
        _commit_core_close()
        return failure


def _commit_core_close():
    g["phase"] = "closing" if g["wake_tk"] is not None else "closed"
    _signal_lifecycle_change()
