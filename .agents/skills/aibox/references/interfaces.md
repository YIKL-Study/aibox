# Installation, interfaces and command reference

## Execution setup

V3.5.0+ portable bundles provide `aibox-cli.exe` (Windows) / `aibox-cli` (Linux), with shared dependencies in the sibling `_internal` directory. Run the executable's absolute path with `--version`, `--help` and `diagnose environment`. No source/Python installation or GUI is required. All `python -m aibox ...` examples below can use this portable CLI prefix instead. V3.4.0 bundles contain only the GUI entry.

### Discover the local CLI

For Windows setup, verify the chosen installed CLI or PATH entry. Setup records the installed paths in the current user's `aibox/install.json` under `APPDATA` before first launch, even if PATH was left unchanged. A packaged GUI refreshes this record at startup. If `APPDATA` is unset, look under the user's home directory. Repeat discovery on each machine. Use a project-specific path only if the user selects that copy.

PowerShell example for a valid 3.4.1+ registration:

```powershell
$aiboxData = if ($env:APPDATA) { $env:APPDATA } else { $HOME }
$install = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $aiboxData 'aibox/install.json') | ConvertFrom-Json
$cli = $install.cli_path
$validCli = {
    param($candidate)
    $candidate -and [IO.Path]::IsPathRooted($candidate) -and
        ((Split-Path -Leaf $candidate) -ieq 'aibox-cli.exe') -and
        (Test-Path -LiteralPath $candidate -PathType Leaf) -and
        (Test-Path -LiteralPath (Join-Path (Split-Path -Parent $candidate) '_internal') -PathType Container)
}
if ((-not (& $validCli $cli)) -and $install.exe_path) {
    $cli = Join-Path (Split-Path -Parent $install.exe_path) 'aibox-cli.exe'
}
if (-not (& $validCli $cli)) {
    throw 'aibox CLI is missing or the record is stale. Open the intended packaged GUI once.'
}
& $cli --version
& $cli diagnose environment
```

On Linux, read `cli_path` or check the sibling `aibox-cli` in the same way using your shell or a local JSON parser. Verify the executable and its adjacent `_internal` directory. If the file is missing, check a known extracted directory or start the intended packaged GUI once. Never choose an older PATH wrapper simply because that GUI is closed.

For source development, use a matching Python environment (Python ≥ 3.10, recommended 3.12) and `python -m pip install -e .` in the actual source root. The installed `aibox` console command is equivalent to `python -m aibox`; the same-named frozen GUI binary is not.

Most commands do not need Node. LVGL font conversion from source requires Node and `npm ci --prefix tools/lvgl`; full GUI packages bundle the converter/runtime. Hardware drivers, Linux device permissions and BLE system services are still OS responsibilities.

## CLI sessions (3.5.0+)

- `aibox-cli session tools` lists operations. `session tools NAME` describes arguments. `session guide` lists topic names. These commands work without starting a worker.
- `session start` returns `data.session_id`. Optional `--project FILE` binds that project and its logs. Otherwise the current directory is the base and `--log-dir DIR` overrides the default. Only the starting environment is inherited.
- `session call ID NAME` executes once. Add `--stdin` (JSON object on stdin), `--file params.json` or `--args '{}'`. Use `{"document": ...}` for task_validate/task_start and `{"job_id": "...", "after": 0}` for job_status. Use `session call ID capabilities` to check the selected worker.
- `session list` shows live sessions. `session stop ID` cancels jobs and disconnects. Do not stop other users' work. No automatic resend after uncertain outcomes.
- A local named pipe (Windows) or Unix socket (Linux) connects separate CLI invocations. USB devices remain on that host.

## Shared connections

Use the CLI on the same machine. Replace `ID` with the intended 4.0+ session ID from `session list`. Verify its project and base directory before inspecting connections.

```bash
aibox-cli session list
aibox-cli session tools connections
aibox-cli session call ID connections
```

Check `ok`, then inspect `data.ble`, `data.ssh` and `data.gdb`. Each entry reports `connected`, `connection_id` and the attached window count `views`. Discovery omits credentials and private view IDs. Use the normal BLE, SSH and GDB operations in the owning CLI session without a `view_id`.

In **概览 → 共享连接**, select the local session and bind an existing connection by type. Detach before switching. New windows start unbound. The GUI uses `connection_attach(kind, connection_id, client_pid)` and passes the returned `view_id` to supported operations. Leave this binding to the GUI. A replacement connection requires a fresh view even if the device name matches. On `CONNECTION_CHANGED` inspect the current state and avoid replaying uncertain actions.

Closing the window or using `connection_detach(view_id)` releases that view, its BLE subscriptions and its own SSH terminal channel as applicable. Explicitly disconnecting a shared connection affects **all** its clients. Independent GUI connections, the serial bridge and one-shot tasks retain their existing behavior.

## Session commands

Always inspect actual schemas first. All tools use `ok` plus `data` or `error`.

| Group | Actual tool names | Guidance |
| --- | --- | --- |
| Discovery | `capabilities`, `project_inspect`, `devices_list`, `gui_control` | `gui_control(pid, action, port, baud)`, action `status/open/close`; select a known instance |
| Shared connections | `connections`, `connection_attach`, `connection_detach` | Inspect existing connections with `connections`. See [window binding and ownership](#shared-connections). |
| Tasks | `task_validate`, `task_start`, `job_status`, `job_cancel` | Read `aibox-cli session guide task`; poll through completion, use returned cursor |
| Evidence | `logs_read`, `timeline_read` | Use `job_id` for task evidence; otherwise the bound service log directory |
| BLE setup | `ble_scan`, `ble_connect`, `ble_services` | Scan returns device identifiers, not universal cross-platform MAC addresses |
| BLE operations | `ble_read`, `ble_write`, `ble_subscribe`, `ble_events`, `ble_disconnect` | Use discovered UUID/property. `ble_write` uses `hex_data`, `response`, optional `chunk_size`/`interval_ms`; events need cursor/lost handling |
| LoRa | `lora_tool` | `aibox-cli session guide lora`, operations `decode/encode/airtime/payload/mac`; `keys_env` maps key types to environment-variable names |
| CAN | `can_tool` | `aibox-cli session guide can`, `inspect/database/decode/encode/log/signals`; offline only |
| Binary protocol | `protocol_tool` | `aibox-cli session guide protocol`, `validate/decode/encode/stream/test/replay`; check test `passed`, stream residual/error counts |
| Typed codecs | `codec_tool` | `aibox-cli session guide codec`, format `matter/cbor`, operation `decode/encode`; plain CBOR JSON may be unavailable when lossy |
| Debug | `debug_tool` | `aibox-cli session guide debug`, operation `scpi/rtt/itm`; long capture via a `debug` task for cancellation |
| Assets | `resource_convert` | kind `image/font/color`, parameters from current schema and application version |
| Calculations | `calculator` | `name` and `parameters`; `name=""` returns the catalog with parameter names/defaults |
| Device profiles | `device_profile_tool` | See `aibox-cli session guide device`. Bind a project before calling the tool. Use `scan` for USB matches. Both `task` and `workflow` prepare documents without execution. |
| Unit workflow | `firmware_manifest`, `production_start` | `aibox-cli session guide production`, validate hashes/snapshot, explicit serial number and retest intent |
| Health | `diagnostics` | `environment` or bounded offline `soak`; for long checks prefer a cancellable `diagnose` task |

Current task types include `build`, `crash`, `context`, `network`, `gdb`, `linux`, `serial`, `esp`, `flash`, `modbus`, `http`, `mqtt_publish`, `ble`, `lora`, `can`, `protocol`, `codec`, `debug`, `diagnose`, `monitor`, `production`, `assert`, `wait`, `mark`, `snapshot`. Check `capabilities.task_steps` for available parameters. Paths resolve relative to the bound project/session base. Use absolute paths if ambiguous.

## CLI discovery and bounded evidence

Use the resolved portable CLI or installed Python CLI for the following commands, not the GUI executable. `COM9`, UUIDs and file/log paths are placeholders to resolve before a real action.

```bash
python -m aibox --help
python -m aibox where
python -m aibox launch
python -m aibox ctrl status
python -m aibox ctrl open --port COM9 --baud 115200
python -m aibox ctrl close
python -m aibox read --log-dir "/actual/log/dir" --tail 50 --json
python -m aibox read --log-dir "/actual/log/dir" --since 5m --dir RX --grep Error --context 3
python -m aibox stats --log-dir "/actual/log/dir"
python -m aibox mark --log-dir "/actual/log/dir" --text "before-request"
python -m aibox snapshot --log-dir "/actual/log/dir" --last 10m --out context.txt
python -m aibox timeline --log-dir "/actual/log/dir" --limit 100
python -m aibox activity list --project board.aibox.json --limit 20
python -m aibox activity export --log-dir "/actual/log/dir" --job-id JOB_ID --output context.json
```

`activity list` returns local `events`, `sessions` and `devices`. Scope either command with `--project` or `--log-dir`. For a session job use the session log root and actual job ID. Confirm completion via `job_status` or the task report since activity history can be incomplete. Export to a new local JSON file. Add `--include-logs` only when needed and inspect the export before sharing. Masking covers known fields only.

`where` returns an instance array. A nonzero exit can mean no GUI is running. Choose the window by project and port. Use `ctrl status --pid PID` or session `gui_control` with the actual process ID. For multiple windows, supply `--pid` unless a unique connected port identifies the intended window. Check older builds with `--help`. `read` defaults to today's log files, so select `--date YYYYMMDD` for historical evidence. Avoid `--follow` for normal bounded analysis.

## Serial ownership and recovery

In 4.1+, inspect `where` or the instances in `devices_list`. Confirm the actual GUI with `ctrl status --pid PID`. Query a particular port with `ctrl status --pid PID --port COM3`, substituting the real values. Older GUIs may only report their main port. These records cover aibox GUI reservations, so an absent entry does not guarantee that the OS will allow opening a port.

- Read each `serial_owners` entry's `pid`, `port`, `baud`, `owner`, `state` and `observers`. For `owner=main` and `state=connected`, use the existing CLI bridge for the selected GUI. A lane listed under `observers` is passive. Removing a viewer only requires `解除共享` in that lane.
- An owner of `dual_a` or `dual_b` is an independent port. Use its GUI controls for I/O or release. Leave `boot`, `modbus`, `esp`, `automation` and `production` reservations alone. Do not retry directly, reroute to another window or force-close a device.
- For an opening, closing, failed release or active `serial_reconnect`, stop sending. Auto-reconnect is an opt-in GUI setting for the main connection. It uses a unique USB VID, PID and serial number. After recovery the port number can change. Recheck the actual port, PID and baud. Do not replay previous commands or resume tasks on the evidence of a reconnect alone.
- `ctrl close` cancels a pending recovery or closes the live main connection. Use it only when authorized for either outcome. A confirmed release is required before opening that port for an exclusive task.

## CLI actions (only within the requested target/scope)

```bash
python -m aibox send --port COM9 --baud 115200 --text "AT" --crlf --expect "OK" --timeout 3 --log-dir "/actual/log/dir"
python -m aibox send --port COM9 --hex "41 54 0d 0a" --expect "OK" --timeout 3 --log-dir "/actual/log/dir"
python -m aibox send --pid 1234 --port COM9 --text "AT" --crlf --expect "OK" --timeout 3
python -m aibox detect --flasher daplink
python -m aibox flash --firmware app.hex --flasher daplink
python -m aibox flash --firmware app.bin --flasher ymodem --port COM9 --baud 115200
python -m aibox esp flash --port COM9 --file 0x0 bootloader.bin --file 0x10000 app.bin
python -m aibox modbus read --mode tcp --host 192.168.1.10 --address 0 --count 4
python -m aibox ble scan --timeout 5 --name Sensor
python -m aibox ble read --device DEVICE_ID --characteristic UUID
python -m aibox ble listen --device DEVICE_ID --characteristic UUID --seconds 5
python -m aibox task validate task.json
python -m aibox task run task.json --log-dir "/actual/log/dir"
```

Port, BIN address, chip and protocol must match the real board. `flash` uses `--firmware` and `--flasher`, **not** `--file`/`--type`; ESP separately uses repeated `--file ADDRESS BIN`. Serial XMODEM/YMODEM transfer requires a compatible target bootloader, not merely any STM32 ROM boot mode. Detection can interact with a probe/bootloader; don't call it an entirely passive OS enumeration. BLE scan is RF activity; `devices_list` does not scan BLE.

The default `--flasher daplink` selects the pyOCD backend for DAPLink (CMSIS-DAP), ST-Link V2/V3, J-Link (requires the SEGGER driver) and Picoprobe. Existing commands and task backend IDs still work in 4.0.2. Starting in 4.0.2, pyOCD detection uses attach mode. Detection and programming turn off automatic unlocking. Stop if a probe reports a locked target or a failed protection check. For a connection test or an explicit target, follow [the STM32 probe connection check](stm32.md#check-a-pyocd-probe-connection). Options for `detect` can differ from `flash`; check each command's own help.

CLI BLE `services/read/write/listen` opens and closes a session per command. For subscribe-before-write use a BLE task or a persistent session. An accepted write, especially write-without-response, does not prove device-level execution.

## Offline CLI examples

These do not access hardware. Real file inputs must exist; outputs should use new filenames.

```bash
python -m aibox data integer --value=-1 --signed --width 8
python -m aibox data check --value 123456789 --mode text --algorithm CRC-16/MODBUS
python -m aibox firmware inspect app.hex
python -m aibox firmware compare old.hex new.hex
python -m aibox calc uart --clock-hz 72000000 --baud 115200
python -m aibox calc timer --clock-hz 72000000 --frequency-hz 1000 --duty-percent 25
python -m aibox resource color '#FF0000'
python -m aibox resource image input.png --out image.c --mode lvgl9 --pixel-format RGB565
python -m aibox diagnose environment
python -m aibox diagnose soak --seconds 1
python -m aibox codec cbor decode --data 'a1 62 6f 6b f5'
```

For complex `--parameters` JSON, prefer --file for session calls or invoke CLI through a process API with an argument list. Shell JSON quoting differs between PowerShell and Bash; don't interpolate imported data as shell code. Inspect `python -m aibox <command> --help` for `lora`, `can`, `protocol`, `codec`, `debug`, `device`, `production`.

CLI generally returns zero when the operation ran, nonzero with stderr on failure. Inspect results too: `firmware compare` can return zero with `equal=false`; `production verify` must inspect `valid`; protocol test must inspect `passed`; unchecked MIC is not authenticity. Don't ignore domain-specific flags.

## V3.2 STM32 development tools

Read [stm32.md](stm32.md) for build_tool, crash_tool, debug_snapshot, network_diagnostics and persistent GDB tools. Additional CLI roots: build/crash/context/net/gdb. Additional task types: build/crash/context/network/gdb. External compiler/IDE/GDB/server are required where applicable; no automatic reset or flashing on connect. Validate the installed version before using these interfaces.


V3.3 Linux SSH/SFTP/PTY, remote commands/logs/diagnostics and deployment tasks: read [linux.md](linux.md), then `aibox-cli session guide linux`. Discover ssh_* / linux_tool before use; verify host identity independently.

## Device panels

In 4.4+ the GUI supports form and JSON editing in 串口 → 设备面板. Start from the bundled examples/panels/motor.json or the following schema.

```json
{"version":1,"title":"Fan","widgets":[
  {"id":"rpm","type":"gauge","label":"Speed","field":"rpm","unit":"RPM","min":0,"max":6000},
  {"id":"set","type":"slider","label":"Set RPM","min":0,"max":6000,"text":"SPEED {value}","ending":"crlf"}
]}
```

Use 1–48 widgets with unique IDs. Incoming lines are flat JSON objects or key=value pairs separated by spaces, commas or semicolons. Bind `field` for value, gauge, plot or indicator (optional numeric `on`, default 1). The gauge, number and slider require min and max. Number accepts decimals from 0 to 6. Number and slider use one literal `{value}` and an optional default. Button uses fixed text or hex. Text may specify ending none, cr, lf or crlf. No scripts, automatic sends or format expressions.

Check the bytes with `panel preview --input FILE --id ID`, adding `--value NUMBER` only for a slider or number. After explicit user approval of a particular device command verify the GUI PID and main port. `panel send` requires the same preview arguments plus `--pid PID --port PORT --confirm`. Never assume that the GUI's separate manual Enable checkbox authorizes a CLI write. Check actual replies to confirm device state.
