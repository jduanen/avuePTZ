#!/usr/bin/env python3
"""
Application for controlling and viewing video from AVUE G50IR-WB36N PTZ camera
"""

import argparse
import functools
import itertools
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import yaml
from yaml import Loader

from flask import (Flask, Blueprint, Response, flash, g, jsonify, redirect, render_template,
                   request, session, url_for, send_from_directory)
from systemd.daemon import notify

class Notification:
    READY    = "READY=1"
    STOPPING = "STOPPING=1"
    WATCHDOG = "WATCHDOG=1"
from werkzeug.security import check_password_hash, generate_password_hash

from Pelco import *


#### FIXME add web server port to defaults

DEFAULTS = {
    'logLevel': "WARNING",
    'address': 1,
    'port': "/dev/ttyUSB0",  ##"/dev/ttyAMA0",
    'baudrate': 4800,
    'watchdog': 15,  # watchdog interval in usecs (15 secs)
    'index': 0,      # "/dev/video0"
    'mqttPort': 1883
}

BAUD_RATES = (4800, 9600)

#### TODO improve these values
PAN_DEGREES_PER_SEC = 18.4  # N.B. measured for NORMAL Speed movement
TILT_DEGREES_PER_SEC = 18.4  #### FIXME


#### TODO put this in a common file
class Watchdog():
    @staticmethod
    def notification(typ):
        try:
            notify(typ)
        except Exception as ex:
            logging.warning(f"Systemd notification ({typ}) failed: {ex}")

    def __init__(self, timeout):
        self.timeout = timeout
        self.timer = None
        if timeout:
            self.timer = threading.Timer(self.timeout, self.handler)
            self.timer.start()
            Watchdog.notification(Notification.READY)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.stop()
        if self.timeout:
            Watchdog.notification(Notification.STOPPING)

    def stop(self):
        if self.timer:
            self.timer.cancel()
        self.timer = None

    def reset(self):
        self.stop()
        self.timer = threading.Timer(self.timeout, self.handler)
        self.timer.start()

    def handler(self):
        if self.timeout:
            Watchdog.notification(Notification.WATCHDOG)
            if self.timer:
                self.reset()


class AVUE(Pelco):
    """Specialization of Pelco-D protocol for the AVUE G50IR-WB36N PTZ camera
    """
    def __init__(self, address, port, baudrate):
        """????
        """
        super().__init__(address, port, baudrate)

        self.IRmode = False
        self.wiperMode = False
        self._irTimer = None
        self._irLock = threading.Lock()

        #### TODO consider removing extended commands

        MOVE_DURATION = 0.0
        INCR_SPEEDS = (Speed.SLOW, Speed.NORMAL, Speed.HIGH)
        MOVE_METHOD_NAMES = ('nop', 'up', 'down', 'right', 'rightUp', 'rightDown', 'left', 'leftUp', 'leftDown')
        MOVE_METHOD_SPECS = zip(MOVE_METHOD_NAMES, itertools.product([None, True, False], repeat=2))

        def moveMethodClosure(pan, tilt):
            """Closure for generating continuous camera movement methods
              Inputs:
                pan: bool that pans CW if True, CCW if False, and does not pan if None
                tilt: bool that tilts up if True, down if False, and does not tilt if None
            """
            def move(speed=Speed.NORMAL):
                """Move the camera in the given direction(s) at the given speed

                  N.B.  This starts the camera in motion and it must be stopped at some point

                  Inputs:
                    speed: Speeed value indicating the movement speed in each of the selected directions
                """
                self.motion(pan, tilt, speed, speed)
            return move

        def moveIncrMethodClosure(pan, tilt):
            """Closure for generating incremental camera movement methods
              Inputs:
                self: ?
                pan: bool that pans CW if True, CCW if False, and does not pan if None
                tilt: bool that tilts up if True, down if False, and does not tilt if None
            """
            def moveIncr(duration=MOVE_DURATION, incr=0):
                """Move the camera in the selected direction(s) by a given increment

                  This moves for a fixed amount of time given at a speed given by the
                   value of 'incr'

                  Inputs:
                    duration: a float indicating the number of msecs to move in each axis
                    incr: an int indicating the move increment -- 0=small, 1=medium, 2=large
                """
                assert duration >= 0.0, f"Invalid duration: {duration}"
                assert incr in (0, 1, 2), f"Invalid increment '{incr}', must be in (0, 1, 2)"
                self.motion(pan, tilt, INCR_SPEEDS[incr], INCR_SPEEDS[incr])
                time.sleep(duration)
                self.stop()
            return moveIncr

        for methodName, (pan, tilt) in MOVE_METHOD_SPECS:
            setattr(self, methodName, moveMethodClosure(pan, tilt))
            setattr(self, f"{methodName}Incr", moveIncrMethodClosure(pan, tilt))

    def query(self):
        """Override of a Pelco method that doesn't work with this camera
        """
        raise NotImplementedError("Query command not implemented on AVUE camera")

    #### TODO override other methods

    def home(self):
        """Move camera back to home position.
        """
        self.extendedCommand('GotoZeroPan')

    def pan(self, direction, degrees, speed=Speed.NORMAL):
        """Pan the camera a given number of degrees either CW or CCW from the
            current position

          N.B. These movements are really rough estimates and not accurate or repeatable

          Inputs:
            direction: bool that turns the camera CW if True and CCW if False
            degrees: int that indicates the number of degrees to pan the camera
            speed: Speed value that defines the speed of the pan operation
        """
        assert degrees >= 0, "Invalid pan degrees '{degrees}', must be positive"
        self.motion(direction, None, panSpeed=speed)
        time.sleep(degrees / PAN_DEGREES_PER_SEC)
        self.stop()

    def tilt(self, direction, degrees, speed=Speed.NORMAL):
        """Pan the camera a given number of degrees either CW or CCW from the
            current position

          N.B. These movements are really rough estimates and not accurate or repeatable

          Inputs:
            direction: bool that tilts the camera up if True and down if False
            degrees: int that indicates the number of degrees to tilt the camera
            speed: Speed value that defines the speed of the tilt operation
        """
        assert degrees >= 0, "Invalid tilt degrees '{degrees}', must be positive"
        self.motion(None, direction, tiltSpeed=speed)
        time.sleep(degrees / TILT_DEGREES_PER_SEC)
        self.stop()

    def azimuth(self, degrees):
        """Move the camera to the given degrees of azimuth from the zero position

          This will first pan to the zero postition and then move to the given
           azimuth.  It will go CW or CCW, whichever distance is shorter.

          N.B. These movements are really rough estimates and not accurate or repeatable

          Inputs:
            degrees: int indicating degrees of azimuth (from 0 to 360)
        """
        assert 0 <= degrees <= 360, f"Invalid azimuth degrees: {degrees}"
        self.extendedCommand('GotoZeroPan')
        time.sleep(1)
        d = degrees if degrees < 180 else degrees - 180
        self.motion(degrees < 180, None, panSpeed=Speed.NORMAL)
        time.sleep(d / PAN_DEGREES_PER_SEC)
        self.stop()

    def elevation(self, degrees):
        """Move the camera to the given degrees of elevation from the zero position

          N.B. These movements are really rough estimates and not accurate or repeatable

          Inputs:
            degrees: int indicating degrees of elevation (from 0 to 180)
        """
        assert 0 <= degrees <= 180, f"Invalid elevation degrees: {degrees}"
        #### FIXME figure out a way to home the elevation
        raise NotImplementedError("TBD")

    IR_AUTO_OFF_SECS = 2 * 60 + 30  # auto shut off IR 2 min 30 sec after it's turned on

    def irMode(self, onOff):
        """Turn the IR illuminator on or off

          N.B. The camera automatically shifts to IR mode when the illuminator
               is turned on, and back to normal color mode when it's turned off

          N.B. When turned on, the illuminator is automatically turned back off
               after IR_AUTO_OFF_SECS unless turned off (or back on) sooner

          Inputs:
            onOff: bool that turn the IR illuminator on if True and off if False
        """
        logging.debug(f"irMode: {onOff}")
        with self._irLock:
            if self._irTimer:
                self._irTimer.cancel()
                self._irTimer = None
            self.IRmode = onOff
            self.preset("Call" if onOff else "Set", 62)
            if onOff:
                self._irTimer = threading.Timer(self.IR_AUTO_OFF_SECS, self._irAutoOff)
                self._irTimer.start()

    def _irAutoOff(self):
        """Timer callback that turns the IR illuminator back off after IR_AUTO_OFF_SECS
        """
        logging.debug("irMode: auto-off after timeout")
        self.irMode(False)

    def wiper(self):
        """Run the camera's wiper for five cycles
        """
        #### FIXME set a timer to turn this off after 30 secs
        ##self.wiper = True
        self.preset("Call", 63)


def run(options):
    '''
    for s in ('TERM', 'HUP', 'INT'):
        sig = getattr(signal, 'SIG'+s)
        signal.signal(sig, shutdownHandler)
    '''
    app = Flask(__name__) ## , instance_relative_config=True)
    cam = AVUE(options.address, options.port, options.baudrate)

    notify(Notification.READY)

    MOVE_FUNCS = {
        'Up': cam.up,
        'Down': cam.down,
        'Left': cam.left,
        'LeftUp': cam.leftUp,
        'LeftDown': cam.leftDown,
        'Right': cam.right,
        'RightUp': cam.rightUp,
        'RightDown': cam.rightDown
     }

    if options.mqttBroker:
        from avueMQTT import HAMqtt
        HAMqtt(cam, MOVE_FUNCS, f"http://{socket.getfqdn()}:8080",
               options.mqttBroker, options.mqttPort,
               os.environ.get('MQTT_USERNAME'), os.environ.get('MQTT_PASSWORD')).start()

    @app.route('/favicon.ico')
    def favicon():
        return send_from_directory(os.path.join(app.root_path, 'static'),
                                   'favicon.ico', mimetype='image/png')

    @app.route('/hello/<name>')
    def hello(name):
        return f"Hello, World: {name}"

    @app.route('/')
    def index():
        return redirect(url_for('camera'))

    @app.route('/motion')
    def motion():
        res = render_template('./motion.html', autoFocus=cam.autoFocusMode,
                              autoIris=cam.autoIrisMode, agc=cam.AGCmode,
                              awb=cam.AWBmode, blc=cam.BLCmode, ir=cam.IRmode,
                              wiper=cam.wiperMode)
        return res
    @app.route('/mobile')
    def mobile():
        res = render_template('./mobile.html', autoFocus=cam.autoFocusMode,
                              autoIris=cam.autoIrisMode, agc=cam.AGCmode,
                              awb=cam.AWBmode, blc=cam.BLCmode, ir=cam.IRmode,
                              wiper=cam.wiperMode)
        return res

    @app.route('/move')
    def move():
        direction = request.args.get('direction')
        s = request.args.get('speed')
        speed = int(s) if s else 0
        logging.debug(f"MOVE: {direction} @ {speed}")
        if direction == 'Stop':
            cam.stop()
        else:
            if direction:
                MOVE_FUNCS[direction](speed)
        return("nothing")
        '''
        j = {'foo': 1}
        return(j)
        '''

    @app.route('/wiper')
    def wiper():
        cam.wiper()
        return("nothing")

    @app.route('/zoom')
    def zoom():
        d = request.args.get('direction')
        speed = 2  #### FIXME
        if d == 'Stop':
            logging.debug("ZOOM: Stop")
            cam.stop()
        else:
            direction = d == "In"
            logging.debug(f"ZOOM: {direction} @ {speed}")
            cam.zoom(direction, speed)
        return("nothing")

    @app.route('/focus')
    def focus():
        d = request.args.get('direction')
        speed = 2  #### FIXME
        if d == 'Stop':
            logging.debug("FOCUS: Stop")
            cam.stop()
        else:
            direction = d == "Near"
            logging.debug(f"FOCUS: {direction} @ {speed}")
            cam.focus(direction, speed)
        return("nothing")

    @app.route('/autoFocus')
    def autoFocus():
        auto = False if request.args.get('auto') == 'false' else True
        cam.autoFocus(auto)
        logging.debug(f"AUTO_FOCUS: {auto}, {type(auto)}")
        return("nothing")

    @app.route('/iris')
    def iris():
        d = request.args.get('direction')
        speed = 2  #### FIXME
        if d == 'Stop':
            logging.debug("IRIS: Stop")
            cam.stop()
        else:
            direction = d == "Open"
            logging.debug(f"IRIS: {direction}")
            cam.iris(direction)
        return("nothing")

    @app.route('/autoIris')
    def autoIris():
        auto = False if request.args.get('auto') == 'false' else True
        cam.autoIris(auto)
        logging.debug(f"AUTO_IRIS: {auto}")
        return("nothing")

    @app.route('/AGC')
    def agc():
        m = request.args.get('mode')
        speed = 2  #### FIXME
        if m == 'Stop':
            logging.debug("AGC: Stop")
            cam.stop()
        else:
            mode = m == "On"
            logging.debug(f"AGC: {mode}")
            cam.AGC(mode)
        return("nothing")

    @app.route('/autoGain')
    def autoGain():
        auto = False if request.args.get('auto') == 'false' else True
        cam.AGC(auto)
        logging.debug(f"AGC: {auto}")
        return("nothing")

    @app.route('/IR')
    def ir():
        mode = False if request.args.get('mode') == 'false' else True
        logging.debug(f"IR: {mode}")
        cam.irMode(mode)
        return("nothing")

    @app.route('/AWB')
    def awb():
        mode = False if request.args.get('mode') == 'false' else True
        logging.debug(f"AWB: {mode}")
        cam.AWB(mode)
        return("nothing")

    @app.route('/BLC')
    def blc():
        mode = False if request.args.get('mode') == 'false' else True
        logging.debug(f"BLC: {mode}")
        cam.BLC(mode)
        return("nothing")

    @app.route('/home')
    def home():
        cam.home()
        return("nothing")

    @app.route('/zoomWide')
    def zoomWide():
        def do_zoom():
            cam.zoom(False, 2)
            time.sleep(5)
            cam.stop()
        threading.Thread(target=do_zoom, daemon=True).start()
        return("nothing")

    # Shared frame buffer — background thread keeps this current
    frame_holder = [None]
    frame_lock = threading.Lock()

    def capture_loop():
        cmd = [
            'ffmpeg',
            '-fflags', '+nobuffer', '-flags', '+low_delay',
            '-probesize', '32', '-analyzeduration', '0',
            '-i', f"/dev/video{options.index}",
            '-vf', 'yadif',
            '-f', 'image2pipe',
            '-vcodec', 'mjpeg',
            '-q:v', '5',
            'pipe:1'
        ]
        while True:
            logging.info("capture_loop: starting FFmpeg")
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

                # Drain stderr in background so it never blocks FFmpeg
                stderr_lines = []
                def _drain(pipe=proc.stderr):
                    for raw in pipe:
                        stderr_lines.append(raw.decode(errors='replace').rstrip())
                threading.Thread(target=_drain, daemon=True).start()

                buf = b''
                frames = 0
                while True:
                    chunk = proc.stdout.read(8192)
                    if not chunk:
                        break
                    buf += chunk
                    start = buf.find(b'\xff\xd8')
                    end = buf.find(b'\xff\xd9', start + 2) if start != -1 else -1
                    if start != -1 and end != -1:
                        with frame_lock:
                            frame_holder[0] = buf[start:end + 2]
                        buf = buf[end + 2:]
                        frames += 1
                        if frames == 1:
                            logging.info("capture_loop: first frame captured")

                proc.wait()
                for line in stderr_lines[-10:]:
                    logging.error("FFmpeg: %s", line)
                logging.warning("capture_loop: FFmpeg exited after %d frames", frames)
            except Exception as ex:
                logging.error("capture_loop: %s", ex)
            time.sleep(1)

    threading.Thread(target=capture_loop, daemon=True).start()

    @app.route('/snapshot')
    def snapshot():
        with frame_lock:
            frame = frame_holder[0]
        if frame is None:
            return '', 503
        return Response(frame, mimetype='image/jpeg',
                        headers={'Cache-Control': 'no-cache, no-store'})

    @app.route('/stream.mjpg')
    def stream():
        def gen():
            last = None
            while True:
                with frame_lock:
                    frame = frame_holder[0]
                if frame is None or frame is last:
                    time.sleep(0.01)
                    continue
                last = frame
                yield (b'--frame\r\nContent-Type: image/jpeg\r\n'
                       b'Content-Length: ' + str(len(frame)).encode() + b'\r\n\r\n' +
                       frame + b'\r\n')
        return Response(gen(), mimetype='multipart/x-mixed-replace; boundary=frame',
                        headers={'Cache-Control': 'no-cache, no-store'})

    @app.route('/camera')
    def camera():
        return render_template('./camera.html', autoFocus=cam.autoFocusMode,
                               ir=cam.IRmode, wiper=cam.wiperMode)

    # ---- REST API ----

    def _cam_state():
        return {
            'camOn':      cam.camOn,
            'autoFocus':  cam.autoFocusMode,
            'autoIris':   cam.autoIrisMode,
            'AGC':        cam.AGCmode,
            'AWB':        cam.AWBmode,
            'BLC':        cam.BLCmode,
            'IR':         cam.IRmode,
            'wiper':      cam.wiperMode,
            'panSpeed':   cam.panSpeed,
            'tiltSpeed':  cam.tiltSpeed,
            'zoomSpeed':  cam.zoomSpeed,
            'focusSpeed': cam.focusSpeed,
        }

    @app.route('/api/state')
    def api_state():
        return jsonify(_cam_state())

    @app.route('/api/ir', methods=['GET', 'PUT'])
    def api_ir():
        if request.method == 'PUT':
            body = request.get_json(silent=True) or {}
            enabled = body.get('enabled')
            if not isinstance(enabled, bool):
                return jsonify({'error': 'enabled must be a boolean'}), 400
            cam.irMode(enabled)
        return jsonify({'enabled': cam.IRmode})

    @app.route('/api/autofocus', methods=['GET', 'PUT'])
    def api_autofocus():
        if request.method == 'PUT':
            body = request.get_json(silent=True) or {}
            enabled = body.get('enabled')
            if not isinstance(enabled, bool):
                return jsonify({'error': 'enabled must be a boolean'}), 400
            cam.autoFocus(enabled)
        return jsonify({'enabled': cam.autoFocusMode})

    @app.route('/api/autoiris', methods=['GET', 'PUT'])
    def api_autoiris():
        if request.method == 'PUT':
            body = request.get_json(silent=True) or {}
            enabled = body.get('enabled')
            if not isinstance(enabled, bool):
                return jsonify({'error': 'enabled must be a boolean'}), 400
            cam.autoIris(enabled)
        return jsonify({'enabled': cam.autoIrisMode})

    @app.route('/api/agc', methods=['GET', 'PUT'])
    def api_agc():
        if request.method == 'PUT':
            body = request.get_json(silent=True) or {}
            enabled = body.get('enabled')
            if not isinstance(enabled, bool):
                return jsonify({'error': 'enabled must be a boolean'}), 400
            cam.AGC(enabled)
        return jsonify({'enabled': cam.AGCmode})

    @app.route('/api/awb', methods=['GET', 'PUT'])
    def api_awb():
        if request.method == 'PUT':
            body = request.get_json(silent=True) or {}
            enabled = body.get('enabled')
            if not isinstance(enabled, bool):
                return jsonify({'error': 'enabled must be a boolean'}), 400
            cam.AWB(enabled)
        return jsonify({'enabled': cam.AWBmode})

    @app.route('/api/blc', methods=['GET', 'PUT'])
    def api_blc():
        if request.method == 'PUT':
            body = request.get_json(silent=True) or {}
            enabled = body.get('enabled')
            if not isinstance(enabled, bool):
                return jsonify({'error': 'enabled must be a boolean'}), 400
            cam.BLC(enabled)
        return jsonify({'enabled': cam.BLCmode})

    @app.route('/api/move', methods=['POST'])
    def api_move():
        body = request.get_json(silent=True) or {}
        direction = body.get('direction')
        if direction == 'Stop':
            cam.stop()
        elif direction in MOVE_FUNCS:
            speed = body.get('speed', Speed.NORMAL)
            if not isinstance(speed, int) or not (speed == Speed.TURBO or Speed.SLOW <= speed <= Speed.HIGH):
                return jsonify({'error': 'speed must be an integer 0-63 or 255'}), 400
            MOVE_FUNCS[direction](speed)
        else:
            return jsonify({'error': f'direction must be one of {list(MOVE_FUNCS.keys()) + ["Stop"]}'}), 400
        return jsonify({'ok': True})

    @app.route('/api/zoom', methods=['POST'])
    def api_zoom():
        body = request.get_json(silent=True) or {}
        direction = body.get('direction')
        if direction == 'Stop':
            cam.stop()
        elif direction in ('In', 'Out'):
            cam.zoom(direction == 'In', 2)
        else:
            return jsonify({'error': 'direction must be In, Out, or Stop'}), 400
        return jsonify({'ok': True})

    @app.route('/api/zoomwide', methods=['POST'])
    def api_zoomwide():
        def do_zoom():
            cam.zoom(False, 2)
            time.sleep(5)
            cam.stop()
        threading.Thread(target=do_zoom, daemon=True).start()
        return jsonify({'ok': True})

    @app.route('/api/focus', methods=['POST'])
    def api_focus():
        body = request.get_json(silent=True) or {}
        direction = body.get('direction')
        if direction == 'Stop':
            cam.stop()
        elif direction in ('Near', 'Far'):
            cam.focus(direction == 'Near', 2)
        else:
            return jsonify({'error': 'direction must be Near, Far, or Stop'}), 400
        return jsonify({'ok': True})

    @app.route('/api/iris', methods=['POST'])
    def api_iris():
        body = request.get_json(silent=True) or {}
        direction = body.get('direction')
        if direction == 'Stop':
            cam.stop()
        elif direction in ('Open', 'Close'):
            cam.iris(direction == 'Open')
        else:
            return jsonify({'error': 'direction must be Open, Close, or Stop'}), 400
        return jsonify({'ok': True})

    @app.route('/api/home', methods=['POST'])
    def api_home():
        cam.home()
        return jsonify({'ok': True})

    @app.route('/api/wiper', methods=['POST'])
    def api_wiper():
        cam.wiper()
        return jsonify({'ok': True})

    @app.route('/api/preset', methods=['POST'])
    def api_preset():
        body = request.get_json(silent=True) or {}
        command = body.get('command')
        preset_id = body.get('id')
        if command not in ('Set', 'Clear', 'Call'):
            return jsonify({'error': 'command must be Set, Clear, or Call'}), 400
        if not isinstance(preset_id, int) or not (0 <= preset_id <= 255):
            return jsonify({'error': 'id must be an integer 0-255'}), 400
        cam.preset(command, preset_id)
        return jsonify({'ok': True})

    app.run(host="0.0.0.0", port="8080")
    logging.debug("Exiting")
    return(0)

def getOpts():
    usage = f"Usage: {sys.argv[0]} [-v] [-L <logLevel>] [-l <logFile>] " + \
      "[-a <address>] [-b <baudrate>] [-p <port>] [-w <watchdog>] [-i <videoIndex>] " + \
      "[-m <mqttBroker>] [--mqttPort <port>]"
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "-L", "--logLevel", action="store", type=str,
        default=DEFAULTS['logLevel'],
        choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
        help="Logging level")
    ap.add_argument(
        "-l", "--logFile", action="store", type=str,
        help="Path to location of logfile (create it if it doesn't exist)")
    ap.add_argument(
        "-a", "--address", action="store", type=int, default=DEFAULTS['address'],
        help="Pelco-D device address of AVUE camera")
    ap.add_argument(
        "-b", "--baudrate", action="store", type=int, default=DEFAULTS['baudrate'],
        choices=BAUD_RATES,
        help="baud rate of the RS-485 connection to the AVUE camera")
    ap.add_argument(
        "-p", "--port", action="store", type=str, default=DEFAULTS['port'],
        help="RS-485 port connected to the AVUE camera")
    ap.add_argument(
        "-v", "--verbose", action="count", default=0,
        help="Enable printing of debug info")
    ap.add_argument(
        "-w", "--watchdog", action="store", type=int, default=DEFAULTS['watchdog'],
        help="secs between watchdog notifications to systemd (0 means no watchdog)")
    ap.add_argument(
        "-i", "--index", action="store", type=int, default=DEFAULTS['index'],
        help="Numerical index of video capture device (postpended to '/dev/video')")
    ap.add_argument(
        "-m", "--mqttBroker", action="store", type=str,
        help="MQTT broker host for Home Assistant integration (disabled if not given)")
    ap.add_argument(
        "--mqttPort", action="store", type=int, default=DEFAULTS['mqttPort'],
        help="MQTT broker port")
    opts = ap.parse_args()

    if opts.logFile:
        logging.basicConfig(filename=opts.logFile,
                            format='%(asctime)s %(levelname)-8s %(message)s',
                            datefmt='%Y-%m-%d %H:%M:%S',
                            level=opts.logLevel)
    else:
        logging.basicConfig(level=opts.logLevel,
                            format='%(asctime)s %(levelname)-8s %(message)s',
                            datefmt='%Y-%m-%d %H:%M:%S')

    if opts.address < 0 or opts.address > 255:
        logging.error(f"Invalid camera address '{opts.address}': must be between 0-255")
        sys.exit(1)

    if opts.baudrate not in BAUD_RATES:
        logging.error(f"Invalid baud rate '{opts.baudrate}': must be be in {list(BAUD_RATES)}")
        sys.exit(1)

    opts.watchdog = 0 if opts.watchdog < 1 else opts.watchdog

    if opts.verbose:
        print(f"    Camera Address:  {opts.address}")
        print(f"    RS-485 Port:     {opts.port}")
        print(f"    RS-485 Baudrate: {opts.baudrate}")
        if opts.watchdog:
            print(f"    Watchdog Interval:  {opts.watchdog} secs")
        else:
            print("    Watchdog not enabled")
        print(f"    Video Capture:   /dev/video{opts.index}")
        print(f"    MQTT Broker:     {opts.mqttBroker or 'disabled'}")
    return opts


if __name__ == '__main__':
    opts = getOpts()
    with Watchdog(opts.watchdog) as dog:
        r = run(opts)
    sys.exit(r)
