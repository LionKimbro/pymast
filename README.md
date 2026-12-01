# PyMaST

PyMaST runs named machines in a Python process. The core coordinates
startup and shutdown and passes mobile stacks between machines.
Workers run on their own threads. A program using Tkinter can declare
TKINTER as a machine and run it on the main thread.

- [Human manual (HTML)](docs/manuals/human/index.html)
- [Agent manual (JSON)](docs/manuals/agent/manual.json)

## Try the notes editor

The editor is a separate distribution that depends on PyMaST. It
opens a UTF-8 note through DISK, displays it on TKINTER, and saves
edits before shutdown. If a write fails, it keeps the note open so
you can retry.

```console
python -m pip install -e . -e ./examples/tk-notes
pymast-notes path/to/notes.txt
```

See the [editor README](examples/tk-notes/README.md) for usage.

## Use the runtime

Install the library alone with `python -m pip install -e .`. PyMaST
requires Python 3.10 or later. Tkinter is required for `run_tk`.

- `configure_system(declarations)` takes a mapping from uppercase
  type names to declarations. A type is a required singleton by
  default. Set `"kind": "instance-based"` for a type that creates
  instances on demand. Each type can supply `providers`, `setup`,
  `dispatch`, and `teardown`. Providers and TKINTER are singletons.
  CORE is reserved for the runtime.
- `run_system()` runs the worker-only core. `run_tk(root)` runs the
  core alongside an application-owned Tk root and must be called
  on main. Both start toward UP, block until final close, and join
  the workers. The application destroys its Tk root after return.
- `get_lifecycle()` returns a detached snapshot. Request a change
  with `set_desired_state(True)` or `set_desired_state(False)`.
  The return value indicates whether the running core accepted it.
  Call `configure_system()` again before a new run.
- `pymast.mobile_stack` provides `create_stack()`, `create_frame()`,
  `push_frame()`, `top_frame()`, and `pop_frame()`. The top frame
  routes the stack. Each frame has a destination type, an optional
  instance address, an operation, and a payload. The stack's
  `REGISTERS` travel with the frames.
- A frame's `TARGET-INSTANCE` defaults to `None`. That routes to the
  configured singleton or creates a fresh instance of an instance-based
  type if its providers are UP. The runtime fills the new address on
  an accepted launch frame. Supply an address to route to an existing
  UP instance of the named type. In a machine hook,
  `get_machine_address()` gives the current instance's address.
  Lifecycle snapshots key singletons by type name and dynamic instances
  by address.
- `submit_stack(stack)` admits fresh work only while UP is desired
  and the destination is UP or eligible for creation.
  A true return transfers custody to the runtime. On a false return,
  the caller still owns the stack.
  The optional flags list accepts `"priority"` and `"settlement"`.
  Use settlement for work that completes an already accepted
  obligation. Priority is FIFO ahead of the normal inbox and takes
  effect at the next dispatch.
- `dispatch(stack)` handles the current frame, updates the
  registers, and arranges the remaining frames. On return, the
  runtime routes a remaining frame as normal settlement. Empty
  stacks are complete. A machine can call `set_machine_busy(True)`
  from a hook to remain UP while waiting for a reply and clear that
  hold when its work is settled. A declared provider stays UP from
  the dependent's RISING through the end of its FALLING.
- A one-shot instance can call `request_machine_retirement()` from
  its handler when its task is done. It forwards any continuation,
  drains accepted work, and exits even while the system desires UP.
  Named settlement remains eligible while the instance is UP.
- A fatal error raises to the host after cooperative worker exit.
  Inspect the cause for diagnostics and use `take_lost_stack()`
  to take interrupted or undeliverable admitted work before the
  next configuration.

The portable Tk host checks one coalesced wake flag with a short
main-thread timer. It runs a bounded batch per turn and leaves Tk
calls on main. The [lifecycle sketch](docs/architecture/headless-singleton-lifecycle.md)
and [transport and Tk sketch](docs/architecture/mobile-transport-and-tk-host.md)
describe the shared guarantees. See the [instance routing sketch](docs/architecture/instance-based-machines.md)
for creation, settlement, and retirement.

## Verify locally

After installing both packages and pytest, run `python -m pytest -q`.
The headless checks cover lifecycle races, custody, priority, and
shutdown settlement. The GUI checks require a desktop with Tk and
drive the editor through a successful close and a recoverable write
failure.
