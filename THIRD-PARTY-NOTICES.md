# Third-party notices

## RoALT

Parts of NIGHT MANAGER are adapted from [RoALT](https://github.com/inspectsoftware/RoALT)
(Rust/TypeScript, ported to Python): the link parser (`features/launch_target.py`), reading
Roblox client logs (`features/roblox_logs.py`), the client tracker and recovery rules
(`features/client_tracker.py`, `features/auto_rejoin.py`), per-client limits
(`features/client_limits.py`), launch-time graphics settings (`features/launch_settings.py`),
free resizing (`features/free_resize.py`), Discord alerts and rich presence, the bandwidth
policy, Roblox update checks, performance profiles and the release-signing scheme; and, from
1.3.0, the disconnect-reason table (`features/disconnect_reasons.py`), outage handling
(`features/outage.py`), account standing (`features/account_standing.py`) and the Roblox
leftovers sweep (`features/roblox_leftovers.py`); and, from 1.4.0, the Windows-protected vault
with its recovery code (`classes/encryption.py`), session refresh and the security checkup
(`features/sessions.py`) and unlock throttling (`features/vault_throttle.py`); and, from 1.5.0,
core placement (`features/cpu_topology.py`), the memory guard (since 1.11.0 the memory recycler,
`features/memory_recycler.py`),
frame timing (`features/frame_timing.py`), the tuner (`features/tuner.py`) and the Windows
check (`features/windows_check.py`); and, from 1.6.0, the command palette
(`utils/command_palette.py`), the command line (`features/cli.py`) and the server browser
(`utils/servers_page.py`); and, from 1.7.0, the Home overview (`utils/home_page.py`).

```
MIT License

Copyright (c) 2026 inspectsoftware

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
