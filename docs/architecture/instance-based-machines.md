# Instance-based machine routing

The core declares machine types independently of their active instances.
A type is a required singleton by default. A declaration with
`"kind": "instance-based"` has no startup instance. TKINTER and dependency
providers are singletons.

## Procedure

1. The top frame's TARGET-MACHINE selects the type. A named route looks
   up that address and checks its type and UP state. None selects the
   configured singleton for a singleton type.
2. For an instance-based type, None requests a fresh address. Admit it
   under the same cutoff as other work. When all providers are UP,
   allocate a unique lowercase address, reserve RISING and its provider
   claims, fill the frame's instance field, and queue the launch stack.
   The core does this atomically under the lifecycle mutex. A decline
   leaves the caller's frame and stack intact.
3. The host launches the instance's worker. Setup completes and publishes
   UP before that worker dispatches its queued launch stack. The instance
   can receive further named work while UP. A hook can read its own
   address with `get_machine_address()`.
4. Each instance holds its own inbox and busy flag. During shutdown it
   drains work, finishes teardown, and releases provider claims. The
   host joins the worker and removes the instance. A committed retirement
   finishes even if desire changes back to UP. Instance addresses are
   never reused during a run.

Fresh creation requires desired UP. Settlement can create an instance
during desired DOWN if every provider is still UP. The program is
responsible for designating legitimate settlement. Explicit named
routes require an UP instance and never create one.

## One-shot instances

A handler can call `request_machine_retirement()` when its instance has
finished its task. Dispatch still forwards any continuation on return.
The request closes fresh admission to that address immediately. Settlement
can reach the instance while it is still UP. If the instance expects a reply
before it can retire, it holds itself UP with `set_machine_busy(True)` and
clears the hold after processing the reply. Teardown starts at a safe point
when the inboxes are empty and the hold has cleared. The core joins the
worker and removes its registry entry even while the system desires UP.
