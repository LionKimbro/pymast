from contextlib import contextmanager
from queue import SimpleQueue
from threading import Event, Thread, current_thread
from unittest.mock import patch

import pytest

from pymast import (
    configure_system, get_lifecycle, lifecycle, run_system,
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
