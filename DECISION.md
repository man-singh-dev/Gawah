# A decision where my first approach was wrong

**The decision.** A wearable can hold words from before it was registered. I had to decide whether to accept that backlog while keeping the promise that nothing captured with the switch off is stored.

**First approach.** I accepted everything captured before registration (`c468c12`). Each event was checked only against the switch history of the device that sent it. No history meant "allowed", because a new device had never been switched off. This seemed right: real backlog was kept, and each wearable answered only for itself.

**How I found out.** I wrote `test_second_device_cannot_bypass_off` (`e52dada`). It switches the first wearable off, registers a second one, and uploads words from the off period through it. The server should have answered `CAPTURED_WHILE_OFF`. It answered `stored`. The other three cases in the test passed, so the switch check itself worked. My mistake was the question it asked: "was this device off?", when the promise belongs to the owner.

**What I changed.** If an event is older than its device, the server now checks all the owner's other devices, including revoked ones. If any was off at that moment, the event is refused (`7d98b54`). After registration, only the device's own switch counts, so leaving an old wearable off does not block a new one.

**What I learned.** Some genuine backlog is now refused, for example when a new wearable replaces one left switched off. I accept that loss. Next time I would test each promise with two devices from the start.
