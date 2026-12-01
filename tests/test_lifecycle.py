from contextlib import contextmanager
from queue import SimpleQueue
from threading import Event, Thread, current_thread
from unittest.mock import patch

import pytest

from pymast import (
    configure_system, get_lifecycle, get_machine_address, lifecycle,
    request_machine_retirement, run_system,
    set_desired_state, set_machine_busy, submit_stack, take_lost_stack,
)
from pymast.mobile_stack import create_frame, create_stack, pop_frame, push_frame


@contextmanager
def run_in_background():
    failures = SimpleQueue()

    def handle_when_test_host_starts():
        try:
            run_system()
        except BaseException as error:
            failures.put(error)

    host = Thread(target=handle_when_test_host_starts, name="test-host", daemon=True)
    host.start()
    try:
        yield
    finally:
        set_desired_state(False)
        host.join(timeout=5)
        assert not host.is_alive(), "Headless run did not close"
        if not failures.empty():
            raise failures.get()


def machine_states():
    return {
        name: machine["state"]
        for name, machine in get_lifecycle()["machines"].items()
    }


def test_panel_rising_keeps_disk_up_until_panel_finishes_teardown():
    panel_rising = Event()
    finish_panel_setup = Event()
    panel_falling = Event()
    finish_panel_teardown = Event()
    disk_saw_panel_rising = Event()
    wait_for_change = lifecycle._lifecycle.wait

    def handle_when_disk_reconsiders_pending_teardown():
        if current_thread().name == "PyMaST-DISK":
            snapshot = get_lifecycle()
            machines = snapshot["machines"]
            if not snapshot["system_should_be_up"] and machines["PANEL"]["state"] == "RISING":
                assert machines["DISK"]["state"] == "UP"
                disk_saw_panel_rising.set()
        return wait_for_change()

    def handle_when_panel_starts_setup():
        panel_rising.set()
        assert finish_panel_setup.wait(timeout=5)

    def handle_when_panel_starts_teardown():
        panel_falling.set()
        assert finish_panel_teardown.wait(timeout=5)

    def handle_when_disk_starts_teardown():
        assert machine_states() == {"DISK": "FALLING", "PANEL": "DOWN"}

    configure_system({
        "DISK": {"teardown": handle_when_disk_starts_teardown},
        "PANEL": {
            "providers": ["DISK"],
            "setup": handle_when_panel_starts_setup,
            "teardown": handle_when_panel_starts_teardown,
        },
    })
    with patch.object(lifecycle._lifecycle, "wait", handle_when_disk_reconsiders_pending_teardown):
        with run_in_background():
            try:
                assert panel_rising.wait(timeout=5)
                assert set_desired_state(False)
                assert disk_saw_panel_rising.wait(timeout=5)
                assert machine_states() == {"DISK": "UP", "PANEL": "RISING"}
                finish_panel_setup.set()
                assert panel_falling.wait(timeout=5)
                assert machine_states() == {"DISK": "UP", "PANEL": "FALLING"}
            finally:
                finish_panel_setup.set()
                finish_panel_teardown.set()

    assert machine_states() == {"DISK": "DOWN", "PANEL": "DOWN"}
    assert not set_desired_state(True)


def test_disk_falling_blocks_panel_start_after_desire_reverses():
    disk_falling = Event()
    finish_disk_teardown = Event()
    host_saw_falling = Event()
    panel_rising = Event()
    disk_threads = []
    wait_for_change = lifecycle._lifecycle.wait

    def handle_when_disk_starts_setup():
        disk_threads.append(current_thread())
        if len(disk_threads) == 1:
            # Switch direction before DISK's first UP publication.
            assert set_desired_state(False)
        else:
            assert not disk_threads[0].is_alive()

    def handle_when_disk_starts_teardown():
        if len(disk_threads) == 1:
            disk_falling.set()
            assert finish_disk_teardown.wait(timeout=5)

    def handle_when_panel_starts_setup():
        assert machine_states() == {"DISK": "UP", "PANEL": "RISING"}
        assert len(disk_threads) == 2
        panel_rising.set()

    def handle_when_lifecycle_waits_for_change():
        if current_thread().name == "test-host":
            snapshot = get_lifecycle()
            machines = snapshot["machines"]
            if snapshot["system_should_be_up"] and machines["DISK"]["state"] == "FALLING":
                assert machines["PANEL"]["state"] == "DOWN"
                host_saw_falling.set()
        return wait_for_change()

    configure_system({
        "DISK": {
            "setup": handle_when_disk_starts_setup,
            "teardown": handle_when_disk_starts_teardown,
        },
        "PANEL": {"providers": ["DISK"], "setup": handle_when_panel_starts_setup},
    })
    with patch.object(lifecycle._lifecycle, "wait", handle_when_lifecycle_waits_for_change):
        with run_in_background():
            try:
                assert disk_falling.wait(timeout=5)
                assert set_desired_state(True)
                assert host_saw_falling.wait(timeout=5)
                finish_disk_teardown.set()
                assert panel_rising.wait(timeout=5)
            finally:
                finish_disk_teardown.set()

    assert machine_states() == {"DISK": "DOWN", "PANEL": "DOWN"}


def test_bad_declarations_leave_configuration_intact():
    providers = ["DISK"]
    configure_system({"DISK": {}, "PANEL": {"providers": providers}})
    providers.clear()

    with pytest.raises(ValueError, match="unknown provider"):
        configure_system({"PANEL": {"providers": ["DISK"]}})
    with pytest.raises(ValueError, match="cycle"):
        configure_system({
            "DISK": {"providers": ["PANEL"]},
            "PANEL": {"providers": ["DISK"]},
        })

    snapshot = get_lifecycle()
    assert snapshot["machines"]["PANEL"]["providers"] == ("DISK",)
    snapshot["machines"]["PANEL"]["state"] = "UP"
    assert machine_states() == {"DISK": "DOWN", "PANEL": "DOWN"}


def test_setup_failure_reaches_host_after_the_worker_exits():
    workers = []
    failure = ValueError("setup failed")

    def handle_when_disk_setup_fails():
        workers.append(current_thread())
        raise failure

    configure_system({"DISK": {"setup": handle_when_disk_setup_fails}})
    with pytest.raises(RuntimeError, match="lifecycle failure") as caught:
        run_system()

    assert caught.value.__cause__ is failure
    assert len(workers) == 1
    assert not workers[0].is_alive()
    assert machine_states() == {"DISK": "RISING"}
    assert not set_desired_state(True)


def test_thread_launch_failure_reaches_host():
    configure_system({"DISK": {}})
    failure = RuntimeError("launch failed")

    with patch.object(Thread, "start", side_effect=failure):
        with pytest.raises(RuntimeError, match="lifecycle failure") as caught:
            run_system()

    assert caught.value.__cause__ is failure
    assert machine_states() == {"DISK": "RISING"}
    assert get_lifecycle()["phase"] == "closed"


def make_stack(target, operation):
    stack = create_stack()
    push_frame(stack, create_frame(target, operation))
    return stack


def wait_for_minimal_up():
    with lifecycle._lifecycle:
        assert lifecycle._lifecycle.wait_for(
            lambda: all(state == "UP" for state in machine_states().values()),
            timeout=5,
        )


def test_admitted_stack_and_settlement_complete_under_desired_down():
    disk_started = Event()
    finish_write = Event()
    result_seen = Event()
    explicit_settlement_seen = Event()

    def handle_when_panel_receives_work(stack):
        operation = pop_frame(stack)["OPERATION"]
        if operation == "EDIT":
            set_machine_busy(True)
            stack["REGISTERS"]["text"] = "admitted edit"
            push_frame(stack, create_frame("PANEL", "RESULT"))
            push_frame(stack, create_frame("DISK", "WRITE"))
            return
        assert operation == "RESULT"
        assert not get_lifecycle()["system_should_be_up"]
        assert stack["REGISTERS"]["written"] == "admitted edit"
        set_machine_busy(False)
        result_seen.set()

    def handle_when_disk_receives_work(stack):
        operation = pop_frame(stack)["OPERATION"]
        if operation == "SETTLE":
            explicit_settlement_seen.set()
            return
        assert operation == "WRITE"
        disk_started.set()
        assert finish_write.wait(timeout=5)
        stack["REGISTERS"]["written"] = stack["REGISTERS"].pop("text")

    configure_system({
        "PANEL": {"providers": ["DISK"], "dispatch": handle_when_panel_receives_work},
        "DISK": {"dispatch": handle_when_disk_receives_work},
    })
    with run_in_background():
        try:
            wait_for_minimal_up()
            assert submit_stack(make_stack("PANEL", "EDIT"))
            assert disk_started.wait(timeout=5)
            assert set_desired_state(False)
            declined = make_stack("PANEL", "EDIT")
            assert not submit_stack(declined, ["priority"])
            assert pop_frame(declined)["OPERATION"] == "EDIT"
            snapshot = get_lifecycle()
            assert snapshot["machines"]["PANEL"]["busy"]
            assert machine_states() == {"PANEL": "UP", "DISK": "UP"}
            assert submit_stack(make_stack("DISK", "SETTLE"), ["settlement"])
            finish_write.set()
            assert result_seen.wait(timeout=5)
            assert explicit_settlement_seen.wait(timeout=5)
        finally:
            finish_write.set()

    assert machine_states() == {"PANEL": "DOWN", "DISK": "DOWN"}
    assert take_lost_stack() is None


def test_priority_is_fifo_and_cannot_preempt_active_dispatch():
    doing_first = Event()
    finish_first = Event()
    seen = []

    def handle_when_disk_receives_priority_test_work(stack):
        operation = pop_frame(stack)["OPERATION"]
        seen.append(operation)
        if operation == "FIRST":
            doing_first.set()
            assert finish_first.wait(timeout=5)

    configure_system({"DISK": {"dispatch": handle_when_disk_receives_priority_test_work}})
    with run_in_background():
        try:
            wait_for_minimal_up()
            assert submit_stack(make_stack("DISK", "FIRST"))
            assert doing_first.wait(timeout=5)
            assert submit_stack(make_stack("DISK", "NORMAL-1"))
            assert submit_stack(make_stack("DISK", "PRIORITY-1"), ["priority"])
            assert submit_stack(make_stack("DISK", "NORMAL-2"))
            assert submit_stack(make_stack("DISK", "PRIORITY-2"), ["priority"])
            assert seen == ["FIRST"]
            assert set_desired_state(False)
        finally:
            finish_first.set()

    assert seen == ["FIRST", "PRIORITY-1", "PRIORITY-2", "NORMAL-1", "NORMAL-2"]


def test_failed_continuation_and_queued_work_return_via_lost_and_found():
    dispatch_started = Event()
    allow_failure = Event()

    def handle_when_disk_receives_unroutable_work(stack):
        dispatch_started.set()
        assert allow_failure.wait(timeout=5)
        pop_frame(stack)
        assert stack["REGISTERS"]["purpose"] == "lost continuation"

    configure_system({"DISK": {"dispatch": handle_when_disk_receives_unroutable_work}})
    with pytest.raises(RuntimeError, match="lifecycle failure") as caught:
        with run_in_background():
            try:
                wait_for_minimal_up()
                packet = make_stack("MISSING", "REPLY")
                push_frame(packet, create_frame("DISK", "FIRST"))
                packet["REGISTERS"]["purpose"] = "lost continuation"
                assert submit_stack(packet)
                assert dispatch_started.wait(timeout=5)
                assert submit_stack(make_stack("DISK", "QUEUED"))
                declined = make_stack("DISK", "INVALID-ADDRESS")
                declined["STACK"][-1]["TARGET-INSTANCE"] = "unknown"
                assert not submit_stack(declined)
            finally:
                allow_failure.set()

    assert "MISSING/REPLY" in str(caught.value.__cause__)
    lost = take_lost_stack()
    assert lost["REGISTERS"] == {"purpose": "lost continuation"}
    assert pop_frame(lost)["OPERATION"] == "REPLY"
    assert pop_frame(take_lost_stack())["OPERATION"] == "QUEUED"
    assert take_lost_stack() is None


def test_implicit_routes_create_distinct_instances_and_named_routes_reuse_them():
    seen = SimpleQueue()
    singleton_seen = SimpleQueue()

    def handle_when_task_receives_addressed_work(stack):
        frame = pop_frame(stack)
        address = get_machine_address()
        assert frame["TARGET-INSTANCE"] == address
        seen.put((frame["OPERATION"], address, current_thread()))

    def handle_when_singleton_receives_addressed_work(stack):
        frame = pop_frame(stack)
        singleton_seen.put((frame["TARGET-INSTANCE"], get_machine_address()))

    configure_system({
        "TASK-1": {"dispatch": handle_when_singleton_receives_addressed_work},
        "TASK": {"kind": "instance-based", "dispatch": handle_when_task_receives_addressed_work},
    })
    assert machine_states() == {"TASK-1": "DOWN"}
    with run_in_background():
        wait_for_minimal_up()
        assert submit_stack(make_stack("TASK-1", "SINGLETON"))
        assert singleton_seen.get(timeout=5) == (None, "task-1")
        explicit = make_stack("TASK-1", "SINGLETON")
        explicit["STACK"][-1]["TARGET-INSTANCE"] = "task-1"
        assert submit_stack(explicit)
        assert singleton_seen.get(timeout=5) == ("task-1", "task-1")

        assert submit_stack(make_stack("TASK", "FIRST"))
        assert submit_stack(make_stack("TASK", "SECOND"), ["priority"])
        spawned = {received[0]: received[1:] for received in (
            seen.get(timeout=5), seen.get(timeout=5),
        )}
        first_address, first_worker = spawned["FIRST"]
        second_address, second_worker = spawned["SECOND"]
        assert (first_address, second_address) == ("task-2", "task-3")
        assert first_worker is not second_worker

        named = make_stack("TASK", "FOLLOW-UP")
        named["STACK"][-1]["TARGET-INSTANCE"] = first_address
        assert submit_stack(named)
        assert seen.get(timeout=5) == ("FOLLOW-UP", first_address, first_worker)

        wrong_type = make_stack("TASK", "WRONG-TYPE")
        wrong_type["STACK"][-1]["TARGET-INSTANCE"] = "task-1"
        assert not submit_stack(wrong_type)
        assert pop_frame(wrong_type)["TARGET-INSTANCE"] == "task-1"
        unknown = make_stack("TASK", "UNKNOWN")
        unknown["STACK"][-1]["TARGET-INSTANCE"] = "task-99"
        assert not submit_stack(unknown)
        assert machine_states() == {"TASK-1": "UP", "task-2": "UP", "task-3": "UP"}

    assert machine_states() == {"TASK-1": "DOWN"}
    assert not first_worker.is_alive()
    assert not second_worker.is_alive()
    assert take_lost_stack() is None


def test_settlement_can_start_instance_and_hold_its_provider_during_shutdown():
    disk_setup = Event()
    finish_disk_setup = Event()
    disk_has_work = Event()
    forward_work = Event()
    task_setup = Event()
    finish_task_setup = Event()
    task_teardown = Event()
    finish_task_teardown = Event()
    seen = SimpleQueue()

    def handle_when_disk_begins_setup():
        disk_setup.set()
        assert finish_disk_setup.wait(timeout=5)

    def handle_when_disk_forwards_admitted_work(stack):
        pop_frame(stack)
        disk_has_work.set()
        assert forward_work.wait(timeout=5)

    def handle_when_task_begins_setup():
        task_setup.set()
        assert finish_task_setup.wait(timeout=5)

    def handle_when_task_receives_launch_stack(stack):
        frame = pop_frame(stack)
        seen.put((frame["OPERATION"], get_machine_address()))

    def handle_when_task_begins_teardown():
        task_teardown.set()
        assert finish_task_teardown.wait(timeout=5)

    configure_system({
        "DISK": {
            "setup": handle_when_disk_begins_setup,
            "dispatch": handle_when_disk_forwards_admitted_work,
        },
        "TASK": {
            "kind": "instance-based",
            "providers": ["DISK"],
            "setup": handle_when_task_begins_setup,
            "dispatch": handle_when_task_receives_launch_stack,
            "teardown": handle_when_task_begins_teardown,
        },
    })
    with run_in_background():
        try:
            assert disk_setup.wait(timeout=5)
            too_early = make_stack("TASK", "BEFORE-PROVIDER")
            assert not submit_stack(too_early)
            assert too_early["STACK"][-1]["TARGET-INSTANCE"] is None
            finish_disk_setup.set()
            wait_for_minimal_up()

            pending = make_stack("TASK", "SETTLE")
            push_frame(pending, create_frame("DISK", "ACCEPT"))
            assert submit_stack(pending)
            assert disk_has_work.wait(timeout=5)
            assert set_desired_state(False)
            assert not submit_stack(make_stack("TASK", "FRESH"))
            forward_work.set()

            assert task_setup.wait(timeout=5)
            assert machine_states() == {"DISK": "UP", "task-1": "RISING"}
            during_setup = make_stack("TASK", "BEFORE-UP")
            during_setup["STACK"][-1]["TARGET-INSTANCE"] = "task-1"
            assert not submit_stack(during_setup, ["settlement"])
            finish_task_setup.set()
            assert seen.get(timeout=5) == ("SETTLE", "task-1")
            assert task_teardown.wait(timeout=5)
            assert machine_states() == {"DISK": "UP", "task-1": "FALLING"}

            assert set_desired_state(True)
            finish_task_teardown.set()
            with lifecycle._lifecycle:
                assert lifecycle._lifecycle.wait_for(
                    lambda: "task-1" not in machine_states(), timeout=5,
                )
            stale = make_stack("TASK", "STALE")
            stale["STACK"][-1]["TARGET-INSTANCE"] = "task-1"
            assert not submit_stack(stale)
            assert submit_stack(make_stack("TASK", "AFTER-REVERSAL"))
            assert seen.get(timeout=5) == ("AFTER-REVERSAL", "task-2")
        finally:
            finish_disk_setup.set()
            forward_work.set()
            finish_task_setup.set()
            finish_task_teardown.set()

    assert machine_states() == {"DISK": "DOWN"}
    assert take_lost_stack() is None


def test_instance_based_types_cannot_be_providers_or_tkinter():
    with pytest.raises(ValueError, match="provider TASK must be a singleton"):
        configure_system({
            "TASK": {"kind": "instance-based"},
            "PANEL": {"providers": ["TASK"]},
        })
    with pytest.raises(ValueError, match="TKINTER must be a singleton"):
        configure_system({"TKINTER": {"kind": "instance-based"}})


def test_failed_instance_setup_preserves_the_admitted_launch_stack():
    failure = ValueError("instance setup failed")

    def handle_when_task_setup_fails():
        assert get_machine_address() == "task-1"
        raise failure

    def handle_when_task_dispatches_after_setup(stack):
        pytest.fail("A launch stack must wait for setup to complete")

    configure_system({
        "TASK": {
            "kind": "instance-based",
            "setup": handle_when_task_setup_fails,
            "dispatch": handle_when_task_dispatches_after_setup,
        },
    })
    assert machine_states() == {}
    with pytest.raises(RuntimeError, match="lifecycle failure") as caught:
        with run_in_background():
            with lifecycle._lifecycle:
                assert lifecycle._lifecycle.wait_for(
                    lambda: get_lifecycle()["phase"] == "running", timeout=5,
                )
            assert submit_stack(make_stack("TASK", "LAUNCH"))

    assert caught.value.__cause__ is failure
    assert pop_frame(take_lost_stack()) == {
        "TARGET-MACHINE": "TASK",
        "TARGET-INSTANCE": "task-1",
        "OPERATION": "LAUNCH",
        "PAYLOAD": None,
    }
    assert take_lost_stack() is None


def test_instance_can_retire_while_system_is_up_after_settling_its_work():
    provider_has_work = Event()
    finish_provider_work = Event()
    final_result_seen = Event()
    task_worker = SimpleQueue()

    def handle_when_disk_receives_instance_work(stack):
        operation = pop_frame(stack)["OPERATION"]
        if operation == "READ":
            provider_has_work.set()
            assert finish_provider_work.wait(timeout=5)
            stack["REGISTERS"]["result"] = "read finished"
        else:
            assert operation == "COMPLETE"
            assert stack["REGISTERS"]["result"] == "read finished"
            final_result_seen.set()

    def handle_when_task_finishes_one_request(stack):
        operation = pop_frame(stack)["OPERATION"]
        if operation == "START":
            task_worker.put(current_thread())
            set_machine_busy(True)
            request_machine_retirement()
            reply = create_frame("TASK", "RESULT")
            reply["TARGET-INSTANCE"] = get_machine_address()
            push_frame(stack, reply)
            push_frame(stack, create_frame("DISK", "READ"))
        else:
            assert operation == "RESULT"
            set_machine_busy(False)
            push_frame(stack, create_frame("DISK", "COMPLETE"))

    def handle_when_task_releases_its_provider():
        assert machine_states() == {"DISK": "UP", "task-1": "FALLING"}
        assert get_lifecycle()["system_should_be_up"]

    configure_system({
        "DISK": {"dispatch": handle_when_disk_receives_instance_work},
        "TASK": {
            "kind": "instance-based",
            "providers": ["DISK"],
            "dispatch": handle_when_task_finishes_one_request,
            "teardown": handle_when_task_releases_its_provider,
        },
    })
    with run_in_background():
        try:
            wait_for_minimal_up()
            assert submit_stack(make_stack("TASK", "START"))
            assert provider_has_work.wait(timeout=5)
            worker = task_worker.get(timeout=5)
            machine = get_lifecycle()["machines"]["task-1"]
            assert machine["state"] == "UP"
            assert machine["retiring"] and machine["busy"]
            fresh = make_stack("TASK", "FRESH")
            fresh["STACK"][-1]["TARGET-INSTANCE"] = "task-1"
            assert not submit_stack(fresh)
            finish_provider_work.set()
            assert final_result_seen.wait(timeout=5)
            with lifecycle._lifecycle:
                assert lifecycle._lifecycle.wait_for(
                    lambda: "task-1" not in machine_states(), timeout=5,
                )
            assert not worker.is_alive()
            assert not submit_stack(fresh, ["settlement"])
            assert machine_states() == {"DISK": "UP"}
        finally:
            finish_provider_work.set()

    assert take_lost_stack() is None
