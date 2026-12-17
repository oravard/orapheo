# AIVoiceControl — editor extension

Lets the AIVoiceControl voice assistant work in VSCodium / VS Code better than by reading the
screen: it reads the whole active file and the selection, and proposes edits shown in the
editor's own diff view, applied to the buffer (undo with Ctrl+Z, not saved) only once you
accept.

Installed and set up by the assistant (settings window, « Applications pilotées »). It serves
its tools on `127.0.0.1:8767` only, to the assistant only (a token written in the assistant's
configuration folder); without that token it does nothing. No shell, no git.

Licence: MIT.
