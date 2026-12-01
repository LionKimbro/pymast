# Mobile transport and Tk host

This slice extends the [headless lifecycle](headless-singleton-lifecycle.md)
to a public stack transport and a main-thread Tk machine.

## Owns

- The core admits stacks, transfers custody, and guards the two inboxes
  and lifecycle facts with one mutex. It starts and joins the workers.
- Each machine owns its dispatch, local state, and outstanding work.
  A machine with an outstanding reply keeps itself available until the
  reply arrives. A standing provider declaration keeps its provider UP.
- The Tk host services the TKINTER machine from the main event loop.
  The application owns the root and its widgets.

## Procedure

1. A stack is a plain record of frames and traveling registers. The
   last frame names the next operation. Submit fresh work only while UP
   is desired and the recipient is actually UP. The insertion and
   cutoff share the lifecycle mutex. An explicit settlement submission
   can cross the cutoff to an UP destination. The caller retains a
   declined submission.
2. A machine takes priority stacks before normal stacks and
   handles one stack at a time. An application dispatcher uses or removes
   the current frame and arranges the remaining frames. The core routes a
   remaining frame as normal settlement or discards an empty stack. An
   undeliverable admitted stack goes to lost-and-found and stops the run
   with a diagnostic so an outstanding reply cannot hang indefinitely.
3. A machine commits FALLING only at a safe point with empty inboxes,
   no outstanding local work, and no active dependents. Keep providers
   UP through teardown. Before reversing direction, finish any already
   committed transition.
4. The Tk host enters mainloop before starting convergence. The core
   publishes a coalesced wake flag. A main-thread timer observes this
   flag and runs eligible Tk work in bounded batches. This portable
   bridge has a short scheduling interval and keeps Tcl calls on main.
   Continue checking the flag through final close. Quit mainloop after
   convergence and worker joins. The host application destroys the root.

## First application

The separately installable notes editor declares TKINTER dependent on
DISK. A save accepted before close can write and return while DOWN is
desired. A failed write preserves the note and requests UP so the user
can recover and retry. The editor owns file paths, text, and error
presentation. PyMaST supplies lifecycle, scheduling, and transport.

## Verification

Exercise both lifecycle race orderings, acceptance and decline custody,
priority selection, and continuation through desired DOWN. Use a real
Tk root to verify thread ownership, a real write during close, and a
recoverable write failure followed by retry and graceful exit.
