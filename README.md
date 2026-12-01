# avuePTZ
Application for controlling and viewing video from an Avue G50IR-WB36N PTZ (Pan/Tilt/Zoom) camera

![Avue PTZ Camera](AVUE_G50IR-WB36N.jpg)

Pictures of the Avue PTZ Camera internals: [Camera Pod](images/PXL_20260207_193859642.jpg), [Pan & Tilt Steppers](images/PXL_20260207_193907250.jpg), [IR Illuminator Pod](images/PXL_20260207_194239122.jpg)

Features and Specifications: [Avue Camera Information](docs/avue.md)

Pelco Control Protocol Information: [Pelco-D Protocol](docs/pelco.md)

## Controller

The controller streams live video from the camera to any browser and accepts commands to control
the PTZ platform and camera functions (zoom, focus, IR illuminator, wiper, backlight compensation, etc.).

It is enclosed in a weatherproof (NEMA) box which connects to the Avue camera via its cable harness
and plugs into 110VAC power. Enclosed is a 24VAC supply for the camera and a USB 5VDC supply for
the Raspberry Pi and its peripherals.

![Camera Controller](controller.jpg)

## Hardware

The control unit is a Raspberry Pi 4B (2GB) with two USB dongles — one to digitize the analog video,
one to send Pelco-D commands to the camera over RS485.
The Pi has been modified with a U.FL connector for an external WiFi antenna.

### NTSC Video Digitizer — Fushicai USBTV007 (EasyCAP)

* USB ID: 1b71:3002
* Captures 720x480 YUYV 4:2:2, interlaced (NTSC 480i)
* Device node: typically **`/dev/video0`**, but can shift to `/dev/video1`
  - The Pi 4's bcm2835 codec and ISP kernel drivers claim `/dev/video10`–`/dev/video23`.
    Depending on which modules are loaded at boot, the USB grabber may land at `/dev/video0`
    or `/dev/video1`. Verify after every kernel or driver change.
  - Pass `-i <index>` to `avuePTZ.py` to select the correct device; update the service
    `ExecStart` line if it changes.
* Verify after boot:
  ```bash
  v4l2-ctl --list-devices          # find the usbtv entry and note its /dev/videoN path
  ```

![Video Digitizer](images/USBTV007.png)

### RS485 Serial Interface — FTDI USB-to-RS485 Dongle

* USB ID: 0403:6001
* Device node: `/dev/ttyUSB0`
* Sends Pelco-D commands to the camera (4800 baud, 8-N-1)
* Install udev rules so the device gets a stable name:
  ```bash
  sudo cp ./99-dtech-rs422_485.rules /etc/udev/rules.d/
  sudo udevadm control --reload-rules
  sudo udevadm trigger
  ```

![RS485 Converter](images/FTD_RS485.png)

## Software

### Architecture

`avuePTZ.py` is a Flask application that handles both video and PTZ control:

* **Video**: A background thread runs FFmpeg continuously, capturing from the configured
  video device (default `/dev/video0`, selected via `-i` flag),
  deinterlacing the 480i NTSC source with `yadif`, and encoding JPEG frames in software.
  The latest frame is stored in a shared memory buffer. The `/snapshot` endpoint returns
  the current frame as `image/jpeg`. The browser polls `/snapshot` in a tight loop and
  draws frames to a `<canvas>` element using `createImageBitmap`. This approach works
  in all browsers including Chrome on Android, which does not support MJPEG in `<img>` tags
  and does not reliably stream HTTP responses via `fetch()`.

* **PTZ control**: HTTP endpoints (`/move`, `/zoom`, `/focus`, `/IR`, `/wiper`, `/home`,
  `/zoomWide`, etc.) send Pelco-D commands over RS485 via `pyserial`. The browser sends
  commands on `mousedown`/`touchstart` and stops on `mouseup`/`touchend`, giving
  hold-to-move behavior with minimal latency.

* **Pelco-D protocol**: Implemented in `Pelco.py`. The `AVUE` class in `avuePTZ.py`
  extends it with camera-specific commands (IR preset 62, wiper preset 63, `GotoZeroPan`
  for home).

### Installation (Raspberry Pi OS Lite, Trixie / Debian 13)

#### 1. System packages

```bash
sudo apt install git ffmpeg python3-systemd python3-serial python3-paho-mqtt
```

`python3-systemd` and `python3-serial` **must** come from apt. They cannot be
pip-installed on Trixie (PEP 668 / externally-managed-environment). The `systemd`
Python package on PyPI does not include the `Notification` class present in older
versions; the apt package is used instead, with a local shim defined in `avuePTZ.py`.

#### 2. Python environment

```bash
cd ~/Code/avuePTZ
python3 -m venv --system-site-packages venv
source venv/bin/activate
pip install -r requirements.txt      # flask, parse, pyyaml
```

`--system-site-packages` lets the venv see the apt-installed `systemd` and `serial` modules.

#### 3. Udev rules

```bash
sudo cp ./99-dtech-rs422_485.rules /etc/udev/rules.d/
sudo udevadm control --reload-rules && sudo udevadm trigger
```

#### 4. Systemd service

```bash
sudo cp etc/systemd/system/avuePTZ.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable avuePTZ
sudo systemctl start avuePTZ
sudo systemctl status avuePTZ
```

The service runs as user `jdn` and uses the venv at `/home/jdn/Code/avuePTZ/venv`.
For Home Assistant, create `/etc/avuePTZ/mqtt.env` with the MQTT credentials
(see [Home Assistant](#home-assistant)). After editing the unit, re-copy it and run
`sudo systemctl daemon-reload` before restarting, or the old arguments stay in effect.
Confirm what is actually running with
`ps -o args= -p $(systemctl show -p MainPID --value avuePTZ)`.

The `-i` flag in `ExecStart` selects the video device index (`-i N` → `/dev/videoN`,
default 0); verify with
`v4l2-ctl --list-devices` and update if it differs from the current setting.

`avueVideo.service` and `avueLogger.service` are **permanently deprecated** (see `DEPRECATED/`).
The Flask app owns `/dev/video1` directly via its background capture thread.

### Web Interface

Navigate to `http://avue.lan:8080` in any browser — redirects automatically to `/camera`.

Works on desktop (Brave, Firefox, Chrome) and mobile (Chrome on Android).

**Controls on `/camera`:**

| Control | Behavior |
|---|---|
| D-pad (8 directions) | Hold to move, release to stop |
| ⌂ center button | Home: `GotoZeroPan` Pelco command |
| Speed slider | Pan/tilt speed 0–63 |
| Zoom +/− | Hold to zoom in/out |
| Zoom Wide | Zooms out for 5 s (reaches full wide from any position) |
| Focus Near/Far | Hold to adjust; AF toggle disables manual buttons |
| IR | Toggle IR illuminator and ICR filter |
| Wiper | Triggers one wiper cycle; button locks for 30 s |

Additional legacy pages: `/motion` (desktop, no video), `/mobile` (mobile, no video).

**Video endpoints:**

| Endpoint | Description |
|---|---|
| `/snapshot` | Latest frame as a single `image/jpeg` |
| `/stream.mjpg` | Continuous `multipart/x-mixed-replace` MJPEG stream (for Home Assistant, VLC, etc.) |

Both are fed from the same capture thread, so extra viewers don't add FFmpeg load.

### Home Assistant

avuePTZ integrates with Home Assistant via **MQTT discovery** (controls) and HA's
**MJPEG IP Camera** integration (video).

**Controls.** Start `avuePTZ.py` with `-m <mqttBroker>` (and optionally `--mqttPort <port>`,
default 1883). Without `-m`, MQTT is disabled.

The broker must be the one HA's MQTT integration is connected to — here, HA's own
**Mosquitto broker add-on** at `192.168.166.5` (`homeassistant.local`). Publishing to any
other broker (e.g. the Mosquitto on gpuServer1) succeeds silently but nothing appears in HA.
Use the IP address: `.local` names need mDNS on the Pi, and an unresolvable name only
produces a retry warning.

The add-on rejects anonymous clients, so credentials are required. They are read from the
`MQTT_USERNAME` / `MQTT_PASSWORD` environment variables, which the service loads from
`/etc/avuePTZ/mqtt.env` (outside the repo, so it is never committed):
```
MQTT_USERNAME=mqttUser
MQTT_PASSWORD=<password>
```
* The variable names must be exact — e.g. `MQTT_USER` is silently ignored and the client
  connects anonymously.
* Usernames are case-sensitive (`mqttUser` ≠ `mqttuser`).
* Use Unix line endings; a Windows `\r` becomes part of the password. Check with `cat -A`.
* The user must be an HA user (*Settings → People → Users*, non-admin is fine) or listed under
  the add-on's `logins:` option. `homeassistant` and `addons` are reserved names.
* `EnvironmentFile=-...` means a missing file is ignored without error.

Test credentials independently of the service:
```bash
mosquitto_sub -h 192.168.166.5 -u mqttUser -P '<password>' -v -t 'avueptz/#' -W 4
```
A device named **Avue PTZ** appears in HA under the MQTT integration with:

| Type | Entities |
|---|---|
| Switch | IR, Auto Focus, Auto Iris, AGC, AWB, BLC |
| Button (nudge) | Pan Left/Right, Tilt Up/Down, Zoom In/Out, Focus Near/Far, Iris Open/Close — each press moves for *Nudge Duration* then stops |
| Button | Stop, Home, Zoom Wide, Wiper, Call Preset, Save Preset |
| Number (config) | Move Speed (0–63), Nudge Duration (0.1–5 s), Preset ID (1–61; 62/63 are reserved for IR/wiper) |

MQTT topics:

| Topic | Description |
|---|---|
| `homeassistant/<component>/avueptz/<object_id>/config` | Retained discovery configs |
| `avueptz/status` | `online` / `offline` (LWT, retained) |
| `avueptz/state` | Retained JSON state; republished within 2 s of any change (incl. IR auto-off and web UI changes) |
| `avueptz/<object_id>/set` | Commands: `ON`/`OFF` for switches, `PRESS` for buttons, a number for numbers |

Move Speed, Nudge Duration and Preset ID are held in memory and reset to defaults
(32, 0.5 s, 1) when avuePTZ restarts.

**Video.** In HA: *Settings → Devices & services → Add integration → MJPEG IP Camera*:
* MJPEG URL: `http://192.168.166.3:8080/stream.mjpg`
* Still image URL: `http://192.168.166.3:8080/snapshot`
* No username/password; leave *Verify SSL* off.

Use the IP rather than `avue.lan`, since HA's containers may not resolve LAN names the same way.
Do **not** use the *Generic Camera* integration with `/stream.mjpg` as its stream source: HA
routes that through go2rtc (WebRTC, with an Opus audio track), which cannot open this source
and fails with `Failed to start the WebRTC stream ... DESCRIBE failed: 404 (Not Found)`.

Example dashboard card:
```yaml
type: vertical-stack
cards:
  - type: picture-entity
    entity: camera.avue_ptz        # name of the MJPEG camera entity you created
    camera_view: live
    show_state: false
  - type: grid
    columns: 4
    square: false
    cards:
      - {type: button, entity: button.avueptz_tilt_up, icon: mdi:arrow-up}
      - {type: button, entity: button.avueptz_tilt_down, icon: mdi:arrow-down}
      - {type: button, entity: button.avueptz_pan_left, icon: mdi:arrow-left}
      - {type: button, entity: button.avueptz_pan_right, icon: mdi:arrow-right}
      - {type: button, entity: button.avueptz_zoom_in, icon: mdi:magnify-plus}
      - {type: button, entity: button.avueptz_zoom_out, icon: mdi:magnify-minus}
      - {type: button, entity: button.avueptz_home, icon: mdi:home}
      - {type: button, entity: button.avueptz_stop, icon: mdi:stop}
  - type: entities
    entities:
      - switch.avueptz_ir
      - switch.avueptz_autofocus
      - button.avueptz_wiper
      - number.avueptz_move_speed
      - number.avueptz_nudge
```

If latency in the HA dashboard becomes a problem, the next step is to feed
`/stream.mjpg` through go2rtc for WebRTC playback. Note that the Generic Camera route
to go2rtc fails (see above), so this would need an explicit go2rtc stream configuration.

### REST API

All endpoints are under `/api/`. State reads use `GET`, mode changes use `PUT` with a
JSON body, and actions use `POST` with a JSON body. All responses are JSON.

The Pelco-D protocol is write-only — there is no way to query the camera directly.
Reads return the locally-tracked state that was last written.

**State snapshot**

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/api/state` | All tracked state as a single JSON object |

Example response:
```json
{
  "camOn": true, "autoFocus": true, "autoIris": true,
  "AGC": true, "AWB": true, "BLC": true, "IR": false, "wiper": false,
  "panSpeed": 32, "tiltSpeed": 32, "zoomSpeed": 2, "focusSpeed": 2
}
```

**Readable/writable modes** — `GET` returns `{"enabled": bool}`, `PUT` accepts `{"enabled": bool}`

| Endpoint | Controls |
|----------|----------|
| `/api/ir` | IR illuminator + ICR filter |
| `/api/autofocus` | Auto-focus on/off |
| `/api/autoiris` | Auto-iris on/off |
| `/api/agc` | Automatic gain control on/off |
| `/api/awb` | Auto white balance on/off |
| `/api/blc` | Backlight compensation on/off |

**Actions** — `POST` with JSON body, returns `{"ok": true}`

| Endpoint | Body | Description |
|----------|------|-------------|
| `/api/move` | `{"direction": "Up\|Down\|Left\|Right\|LeftUp\|LeftDown\|RightUp\|RightDown\|Stop", "speed": 0-63}` | Pan/tilt; Stop halts all motion |
| `/api/zoom` | `{"direction": "In\|Out\|Stop"}` | Zoom |
| `/api/zoomwide` | _(none)_ | Zoom full-wide over 5 s then stop |
| `/api/focus` | `{"direction": "Near\|Far\|Stop"}` | Manual focus |
| `/api/iris` | `{"direction": "Open\|Close\|Stop"}` | Manual iris |
| `/api/home` | _(none)_ | `GotoZeroPan` — return to home position |
| `/api/wiper` | _(none)_ | Run one wiper cycle |
| `/api/preset` | `{"command": "Set\|Clear\|Call", "id": 0-255}` | Pelco-D preset |

Examples:
```bash
# Read all state
curl http://avue.lan:8080/api/state

# Enable IR
curl -X PUT http://avue.lan:8080/api/ir -H 'Content-Type: application/json' -d '{"enabled": true}'

# Pan right at speed 32
curl -X POST http://avue.lan:8080/api/move -H 'Content-Type: application/json' -d '{"direction": "Right", "speed": 32}'

# Stop movement
curl -X POST http://avue.lan:8080/api/move -H 'Content-Type: application/json' -d '{"direction": "Stop"}'

# Call preset 1
curl -X POST http://avue.lan:8080/api/preset -H 'Content-Type: application/json' -d '{"command": "Call", "id": 1}'
```

### Monitoring

```bash
# CPU temperature (Trixie — vcgencmd is in PATH, not /opt/vc/bin)
vcgencmd measure_temp

# WiFi RSSI
iwlist wlan0 scan | grep dBm

# Continuous
while true; do vcgencmd measure_temp; iwlist wlan0 scan | grep dBm; sleep 30; done
```

CPU temperature and WiFi RSSI are also published via MQTT to the
[SensorNet](https://github.com/jduanen/SensorNet) project by `avueLogger.service`.

### Troubleshooting

**No video / black canvas:**
1. Confirm the video device index: `v4l2-ctl --list-devices` — find the usbtv entry
2. Check the usbtv kernel module: `lsmod | grep usbtv` — load with `sudo modprobe usbtv` if missing
3. Check Flask log for `FFmpeg:` error lines — the capture loop logs FFmpeg stderr on failure
4. Verify the USB dongle is recognized: `lsusb | grep 1b71`

**Movement commands return 500:**
* Pan/tilt speed must be in range 0–63 or exactly 255 (Pelco-D limit). Values 64–254 are invalid
  and will raise an assertion error. The speed slider is clamped to 0–63.

**`from systemd.daemon import Notification` ImportError:**
* The Debian `python3-systemd` package does not export `Notification`. A local shim class
  is defined in `avuePTZ.py` — do not add `systemd-python` from PyPI.

**Avue PTZ device doesn't appear in Home Assistant:**

Check the log with `journalctl -u avuePTZ -n 30` (the service runs at `-L WARNING`, so a
successful connection is not logged):

| Log line | Meaning |
|---|---|
| `MQTT: connect to <broker> failed: Not authorized` | Bad or missing credentials. Check `/etc/avuePTZ/mqtt.env` (names, case, line endings — see above) and what the process received: `sudo cat /proc/<pid>/environ \| tr '\0' '\n' \| grep MQTT` |
| `MQTT: cannot reach broker <host>:<port>, retrying` | Host name doesn't resolve, or nothing is listening on that port |
| `MQTT: disconnected from <broker>: ...` repeating | Another client uses the same client ID (`avueptz`) and they keep kicking each other off; a single one right after `Not authorized` is just the broker closing the rejected connection |
| nothing | Connected. Make sure it is HA's broker: subscribe with `mosquitto_sub` as shown above and look for retained `homeassistant/+/avueptz/...` configs and `avueptz/status online` |

Other MQTT clients on the Pi (e.g. rpiTelemetry) don't affect authentication; each connection
authenticates on its own.

## TODO
* Make a tool to set the camera's baudrate
* Enable systemd watchdog integration in `avueControl.service`
* Create a defined startup state for the camera (position, zoom, focus, IR)
