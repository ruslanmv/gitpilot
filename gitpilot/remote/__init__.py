"""Remote control: watch and drive this computer's sessions from another device.

Three parts, in the shape Claude Code's Remote Control has:

* :mod:`.client` runs on the user's own computer. It makes **outbound** HTTPS
  requests only: it pushes the sessions' events to the relay and long-polls it
  for commands. No port is opened and nothing listens for the phone.
* :mod:`.relay` runs on the hosted backend. It keeps, in memory, what each
  paired computer last sent, and passes commands from the owner's browser back.
* :mod:`.store` holds pairings and device tokens (hashed) in the same database
  as web sessions, so a pairing survives a restart of the hosted backend.

A computer is paired once with a short code that the signed-in owner approves;
after that it holds a device token that only reaches the relay's host channel.
The work, the files and the model calls stay on the computer.
"""

from __future__ import annotations

from .client import autostart, get_client, shutdown
from .relay import build_remote_router

__all__ = ["autostart", "build_remote_router", "get_client", "shutdown"]
