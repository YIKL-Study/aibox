# STM32 build, crash, context, GDB and network tools (V3.2+)

Open **AI 工作台 → STM32** for the local tools. Workspace and individual tool views reuse the same GUI pages. Navigation alone does not execute operations or connect to a model API. Version 4.0+ also supports [explicit CLI connection sharing](interfaces.md#shared-connections).

Discover `capabilities`, tool schemas and `aibox-cli session guide stm32` first. These tools require V3.5 or newer; do not assume an older installed CLI/GUI has them. This skill does not install an ARM toolchain, IDE, GDB or debug server.

## Check a pyOCD probe connection

Run the CLI on the machine that owns the USB probe. On Windows, use PowerShell and the `$cli` resolved from [local CLI discovery](interfaces.md#discover-the-local-cli):

```powershell
& $cli --version
& $cli diagnose environment
& $cli detect --help
```

### Programmer preflight

With 4.2+, use `probes` to enumerate without attaching. Use `flash --firmware FILE --base 0x08004000 --check` for a local file check. Use the actual board address for BIN. HEX has embedded addresses. The JSON range excludes `end`. Confirm the digest and intended partition. For an authorized live check use `--check-target` instead of `--check`, with the verified `--probe-id`, `--target`, optional `--frequency` in Hz and trusted `--pack`. A configured map cannot prove the physical part number or partition layout. Neither check writes. Without either check flag the command writes hardware.

Use the same executable for detection. With a CLI whose help lists `--target`, pass the exact pyOCD target name confirmed for the board. For the tested STM32G030F6 board the pyOCD name is `stm32g030f6px`:

```powershell
& $cli detect --flasher daplink --target stm32g030f6px
```

Use `--probe-id` with an exact pyOCD probe ID when more than one is attached. The `daplink` backend supports DAPLink (CMSIS-DAP), ST-Link V2/V3, J-Link (requires the SEGGER driver) and Picoprobe. If pyOCD cannot find the target in its built-in targets or local CMSIS-Pack cache, use `--pack` with the absolute path of a trusted local CMSIS Device Family Pack (`.pack`) for the chip. Available target names depend on the installed packs. Linux uses the same flags with the verified local `aibox-cli` path.

In 4.0.2 and later, pyOCD detection uses `connect_mode=attach` and `resume_on_disconnect=False`. It skips project user scripts and does not request a halt or reset. Detection still connects to the target and its initialization can affect running firmware. Do not promise a passive inspection. On earlier versions, the SDK defaults may halt the target or attempt automatic unlocking on supported locked devices.

Detection, direct programming and automated programming set `auto_unlock=False`. If the target reports a lock or a protection query fails, stop and report the diagnostic. Some targets cannot report protection status. A successful check does not prove that protection is disabled. Never use a reset, an unlock or an erase as a fallback for detection. Authorized programming can still erase and write flash.

Starting in 4.0.1, report the stage that failed and the probe name from the diagnostic.

- `未检测到烧录器` means no supported probe was found. Check the USB connection, drivers and permissions.
- `已检测到烧录器` confirms host discovery only. If the message says `无法连接目标芯片`, check target power, reference voltage, GND, SWDIO and SWCLK, then the debug clock. For a busy probe, check active GDB and flash operations before taking any action.
- Keep target configuration, register access, programming and readback errors distinct. Stop on failure and preserve the specific cause.

A successful explicit-target result confirms the probe connection and ARM CPUID read. `chip_source: configured_target` means the chip field is the configured pyOCD target. The reported Flash capacity comes from its memory map. A connection-test request does not authorize flashing.

Earlier CLI builds can lack `--target`. If you see `multiple values for argument 'probe'`, record the executable, version and bundle commit or source module path and check for an older `aibox.cmd` or source checkout. If target selection is unavailable, report that limit and use native pyOCD for a connection check only when it is already available on the same host and within the requested scope. A native pyOCD success does not verify the aibox integration.

## Build the user's actual project

CLI session `build_tool(operation="inspect", parameters={...})` creates a read-only plan. Supported backends: `cmake`, `make`, `ninja`, `platformio`, `cubeide`, `keil`. Paths use the bound project/session base; `build_dir` and `project_file` are relative to `project_dir`. A bare executable name is looked up on PATH, a custom executable path is relative to the bound base.

```json
{
  "operation": "inspect",
  "parameters": {
    "backend": "cmake",
    "project_dir": "/actual/stm32/project",
    "build_dir": "build",
    "configure": true,
    "configure_args": ["-G", "Ninja", "-DCMAKE_BUILD_TYPE=Debug"],
    "jobs": 4,
    "timeout": 600
  }
}
```

Configure arguments must match the existing project, especially its ARM toolchain file; the example alone does not create a cross compiler. For Make use its actual source Makefile. For CubeIDE choose the installed IDE executable and actual `project/config` target. For Keil choose the installed UV4 executable, `project_file` and target; set the actual artifact directory (often Objects or MDK-ARM/Objects).

After inspection, use an explicitly requested `run`. For long builds prefer a `build` task via `task_validate` → `task_start` → `job_status`, then read the result/report. CLI: `python -m aibox build inspect|run --parameters JSON [--project board.aibox.json]`.

Check build `status`, each command's return code/log path, and diagnostics. A failed build task stops later steps and retains its structured failure result. Successful artifacts include kind/path/size/SHA256 and `modified_during_build`; incremental reuse is possible. `outputs` groups file paths by elf/axf/bin/hex/map. Select the correct image and target address before a separate authorized flash step. Merely finding an old artifact is not proof of a new build or new firmware on the board.

Build scripts are the project's existing executable build logic, not a sandbox. No shell string interpolation is used by aibox. Tool output/logs are bounded and mark truncation. Cancellation kills the build process tree and cannot undo already-written files. Same source-directory builds coordinate through an aibox advisory lock.

## Locate crashes using matching symbols

CLI session `crash_tool` operations:

- `inspect`, parameters `{elf}`: architecture, entry, debug information and hash.
- `symbolize`, parameters `{elf, addresses:["0x08000101"], addr2line:"/actual/tool", timeout:10}`: function/file/line and inline frames. ARM ELF clears the Thumb bit only; no blind subtraction of instruction sizes. `addr2line` can be omitted for PATH discovery.
- `fault`, parameters `{core, registers, stack?, text?, elf?, addr2line?}`: offline Cortex-M explanation; optional PC/LR symbolization.

```json
{
  "operation": "fault",
  "parameters": {
    "core": "cortex-m4",
    "registers": {"cfsr":"0x8200", "hfsr":"0x40000000", "bfar":"0x20010000"}
  }
}
```

Expect PRECISERR/BFARVALID/FORCED, not a proven root cause. MMFAR/BFAR without valid bits are not valid fault addresses. Basic `stack` is exactly `[r0,r1,r2,r3,r12,lr,pc,xpsr]`; do not pass FPU words in place of it. M0/M0+/M23 do not use the M3/M4 CFSR model. Current handler PC can differ from the faulting stacked PC. Never claim source locations using a mismatched ELF, guessed address or missing debug information.

CLI: `python -m aibox crash inspect|symbolize|fault --parameters JSON`.

## Collect unified evidence

CLI session `debug_snapshot(parameters)` accepts `pid`, `files` (<=16), `tail_lines` (0–500), `include_settings` (default false), `output` (new JSON file). It includes selected log provenance, version/dependencies, instance/project metadata, service jobs/report paths, optional file hashes and bounded logs. GUI also includes recent local build and task context.

An explicit GUI PID makes that GUI's log directory authoritative and rejects conflicting project bindings. Otherwise logs belong to the CLI session/bound project, not an arbitrary GUI. A `context` task captures that job's logs and summaries of earlier development steps. A snapshot does not issue hardware commands, connect/reset targets or restart jobs. It is an observation, not continuing synchronization.

Known fields and common credential patterns are scrubbed; arbitrary device/build text is not guaranteed secret-free. Preview before exporting/sharing. CLI: `python -m aibox context collect --parameters JSON --project board.aibox.json`.

## Persistent GDB/MI

On 4.0+ inspect `aibox-cli session call ID connections` before creating another client. If `data.gdb` identifies the intended live connection, use `gdb_operation("status")` in that session and check its ELF and target state. The GUI can bind the same connection under **概览 → 共享连接**. All clients share the target's execution state and breakpoints. Coordinate halt, continue, stepping and breakpoint edits, then recheck status before reading registers or memory.

1. The user must have configured and started a compatible GDB Server. Common examples: OpenOCD/pyOCD 3333, ST-LINK 61234, J-Link 2331; use the actual configured endpoint, not these numbers blindly.
2. `gdb_connect(elf, host, port, gdb, timeout)`. This is an explicit device action and may halt according to the server. GDB auto-loading and function calls are disabled; aibox never implicitly starts the server, resets or flashes.
3. `gdb_operation(operation, parameters)` supports:

| Operation | Parameters / evidence |
| --- | --- |
| status | Connection, target state/stop reason, initial ELF hash and detected symbol-file changes |
| events | `after`, `limit` (<=500); retain next_cursor and inspect lost |
| registers | Named register values |
| backtrace | `limit` (<=100) |
| evaluate | `expression`: variable/register/member/fixed index/address-of; no calls, assignments or arbitrary expressions |
| memory | 32-bit `address`, `size` (1–4096); inspect complete/bytes_read; peripheral reads may have device-defined side effects |
| breakpoint_add | `location`: function, file:line or *0xaddress; optional hardware boolean |
| breakpoint_remove | `number` |
| halt / continue / step / next / finish | Explicit execution control, never automatically replayed |
| wait_stop | `timeout` <=60; inspect stop reason; timeout does not resend continue |
| fault | `core` M3/M4/M7/M33; optional `frame_address`, `extended_frame` to skip 72 FPU bytes before the basic frame |

4. Detach a GUI view to leave GDB and its breakpoints available to the CLI. An explicit `gdb_disconnect` closes the GDB client for every attached view and releases the probe lease. The external server determines target behavior on disconnect. A command timeout can leave target state uncertain. Do not auto-reconnect or replay.

An independent GUI connection remains independent. GDB and aibox flashing use the same advisory probe lease. Detaching a view does not free that lease. Check external IDE ownership separately. Changes or deletion of the on-disk ELF block later symbol-based operations until reconnection with matching symbols. A cached initial hash alone cannot identify the running firmware.

For a CLI or task batch, use `python -m aibox gdb run --parameters JSON`, or task type `gdb`, with `{elf,host,port,gdb?,timeout?,commands:[{operation,parameters?}]}`. One connection is retained for that batch and always closed afterward. For breakpoint workflows use continue → wait_stop → reads; a `running` acknowledgement is not a breakpoint hit.

### Watch variables

Use aibox 5.0 or newer and inspect `aibox-cli session guide stm32`. Reuse the GDB connection that owns the target. Confirm the matching ELF/AXF and a stopped target before reading or writing. Watch accepts up to 16 variable paths such as `counter`, `state.speed`, `ptr->count` or `buf[3]`.

Pass this object to `aibox-cli session call ID gdb_operation --stdin`.

```json
{"operation":"watch_read","parameters":{"expressions":["counter","state.speed"]}}
```

Inspect each row's `type`, `value`, `writable` and any error. After explicit authorization, send a write using that row's original `value` string as `expected_value` and the numeric `status.stop_id` from the same read response. Replace the illustrative values below with the actual read result and requested new value.

```json
{"operation":"watch_write","parameters":{"expression":"counter","value":"0x2A","expected_value":"7","stop_id":12345}}
```

Check the returned `value` and `confirmed`. An out-of-range value is rejected before assignment. An unconfirmed write or lost response needs a fresh read before any further write. A resumed or reconnected target needs a new read. Keep Watch in the persistent session. The separate `gdb run` batch supports the original diagnostic operations.

## Network diagnostics

`network_diagnostics(operation,parameters)`:

- `inspect`: local interfaces/link states/MTU and IPv4 routes, no configuration changes.
- `dns`: `{host,timeout}` resolves one host in a terminable subprocess.
- `tcp`: `{host,port,timeout}` attempts one explicit port, sends no application bytes; inspect connected/attempts/error_code, not just CLI session ok.

No port scan, capture or ICMP ping. TCP success is not proof that GDB/HTTP/MQTT responds correctly. CLI root is `net`; task type is `network`.

## Tasks and profile bindings

Additional task types are `build`, `crash`, `network` (each `{operation,parameters}`), `context` (`{parameters}`), and `gdb` (connection parameters plus commands). Discover the current whitelist. Context can capture previous-step summaries without reading all historical logs.

Device profiles support `@device.elf`, `@device.build_project_dir`, `@device.build_dir`, `@device.gdb_host`, `@device.gdb_port`. Preparing/applying configuration does not execute or connect. Do not edit a running GUI-owned project behind its back.

The repository provides `examples/tasks/stm32-offline.json` and a native PC build example. The host example is **not STM32 firmware and must not be flashed into an MCU**. Real ARM compilation, vendor IDEs and physical probes require validation against the user's actual installation and board.

## USB matching and board verification

```bash
python -m aibox device scan --project board.aibox.json --id board1
python -m aibox device workflow --project board.aibox.json --id board1 --parameters '{"output":"verify.json"}'
python -m aibox task validate verify.json
```

Run from the project directory. Omit `--id` on `scan` to check all profiles. Enumeration is read-only. Inspect `matches[].state` even on exit 0. Resolve `unconfigured`, `missing` or `ambiguous` before proceeding. Confirm the physical target even for `matched`. When authorized, `device select --project board.aibox.json --id board1 --parameters '{"port":"COM9"}'` rechecks `board_config.usb` (VID/PID pair and/or serial) and saves the port to the profile and active project settings without opening it. Use the GUI for changes to GUI-owned projects.

Check `settings.stm32.build`, `settings.port`, `settings.baud` and `board_config`. Specify one build-relative BIN/HEX in `firmware`, a `flash.backend` and `verify` fields `boot`, `command`, `expect` and optional `timeout` (1–60 seconds). Omit `--parameters` to preview the returned `document` without writing a new project-relative task file.

Review the build scripts, target, probe, address and serial command. Only run `python -m aibox task run verify.json --project board.aibox.json` when authorized to build, flash, reset as applicable and query the board. The generated flash step uses `firmware_from` to bind a fresh, hash-checked build artifact. The pyOCD backend uses readback and reset. XMODEM/YMODEM rely on the bootloader and listen on the same port without probe readback or reset. The task asserts the boot marker before sending the version command with CRLF. Check all four step results.

## Firmware history

- Use `aibox-cli library list` and `library show ID` to verify the local immutable copy. Compare with `library diff OLD NEW`. The file timestamp and Git HEAD describe provenance only. They do not establish a clean source tree.
- Use a unique board ID for `library history --board BOARD` or `library last BOARD`. A probe and a serial port can be reused across boards. A serial Boot transfer, detect, standalone verification or unconfirmed attempt must never advance the last successful write. Check the running firmware separately.
- For archived images, start with `flash --version-id ID --check`. Only attach with authorization. For a confirmed write, use the matching probe ID and `--board BOARD --confirm`. Never override the archived address.
- ESP history stores the entire image set. Review every address, SHA-256 and target. Only after explicit approval use `esp flash --record-id N --board BOARD --chip CHIP --port PORT --confirm`. Do not reuse a previous serial port without checking.
- Keep the local archive private. Do not upload firmware, logs, database files or device identifiers with the source code.
