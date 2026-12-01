# Headless singleton lifecycle

## Owns

The core owns the desired direction, the configured singleton registry,
and commitments to actual lifecycle states. The host configures and runs
the core. Each worker establishes and tears down its own service.

## Reads and calls

Configuration maps uppercase type names to declarations. Each declaration
can name singleton providers and supply nullary setup and teardown hooks.
All configured types are required for minimal UP. The core reads these
declarations and calls the hooks on the machine's worker thread.

## Ensures

- One condition mutex guards desired state, actual state, and dependency
  commitments. A worker in RISING, UP, or FALLING holds all its
  declared providers UP.
- A committed transition finishes before a worker responds to a change
  in desire. DOWN releases the provider claims. The host joins the old
  worker before starting another worker for that singleton.
- State publication and desire changes notify waiters. Waiters recheck
  the current facts with the mutex held. Hooks, launches, and joins run
  outside the mutex.
- The public snapshot copies the lifecycle facts at one instant.
  Configuration is copied before use.

## Procedure

1. Configure DOWN singleton records. Reject missing providers and cycles.
2. Start a blocking headless run with desired UP. Under the mutex the
   host selects an eligible DOWN machine whose providers are all UP and
   commits RISING. Start its worker outside the mutex.
3. The worker runs setup, then publishes UP. When DOWN is desired and no
   active dependent remains, the worker commits FALLING under the same
   mutex, runs teardown, and publishes DOWN.
4. The host joins workers after DOWN. While the run is open, a new
   direction can reverse convergence. Close the headless run when DOWN
   is desired, all machines are DOWN, and all workers have been joined.
   Order closing and direction changes under the same mutex.

For this headless slice, a hook or launch exception ends ordinary
convergence, wakes waiters, and reaches the host after started workers
return and are joined. Workers waiting at a safe point exit. Hooks that
are still running can delay the host's return. The snapshot retains the
last states for inspection. The full runtime's diagnostics and service
cleanup during fatal shutdown still need their own sketch.

## Boundary

Work admission, dispatch, mobile stacks, application obligations, and
Tk readiness and host integration belong to later slices. The headless
close checkpoint keeps this slice runnable while those are being defined.

## Verification

Use events to hold PANEL in setup and teardown after it claims DISK.
Switch desire DOWN and verify DISK remains UP until PANEL releases it.
In the other ordering, switch desire DOWN before DISK publishes UP.
Hold DISK in teardown after it commits FALLING, then request UP. Verify
PANEL can only start once DISK establishes its service again.
