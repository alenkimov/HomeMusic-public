# Prepare the next track before switching playback

Status — Accepted

## Context

Resolving or buffering a new track can take several seconds. Replacing the active audio source immediately cuts off the current track and leaves silence until the new stream starts.

## Decision

Keep the current track and queue active while preparing the requested track in a muted standby audio element. Commit the switch once the selected request is ready to play at the intended position. At that point close the old playback event, switch the audio and queue together, and begin accounting for the new track when playback starts.

Treat a pending selection as cancellable. A newer selection supersedes it. Pause and stop cancel it. A failed candidate leaves the current audio playing if it is still available. When the active track ends while a selection is pending, let that selection finish preparing. A reserved item in the manual queue stays eligible until play begins, and cancellation releases its claim.

If the browser allows playback only on the current element, buffer on standby and use the current element for the switch. Initial playback, session restoration, and receiving an explicitly accepted device handoff use the immediate start path.

## Consequences

The player can continue to show the audible track while the selected row indicates loading. The standby consumes resources for one candidate and can be reclaimed when selection changes. If the current track ends first, there can be silence while the next stream buffers.

[Playback and handoff logic](../../web/src/lib/listen.ts) · [Device transfer](../../web/src/lib/playbackDevices.ts)
