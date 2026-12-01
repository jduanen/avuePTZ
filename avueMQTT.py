"""
Home Assistant integration for avuePTZ via MQTT discovery

Publishes discovery configs for the camera's controls (switches, nudge buttons,
numbers), a retained JSON state topic, and an availability (LWT) topic, and
executes commands received on 'avueptz/<object_id>/set'.
"""

import json
import logging
import threading
import time

import paho.mqtt.client as mqtt


DISCOVERY_PREFIX = "homeassistant"
BASE = "avueptz"
AVAIL_TOPIC = f"{BASE}/status"
STATE_TOPIC = f"{BASE}/state"
STATE_POLL_SECS = 2
ZOOM_WIDE_SECS = 5
LENS_SPEED = 2   # zoom/focus speed, same as the web UI

# switch object_id -> (name, state key, camera method name)
SWITCHES = {
    'ir':        ("IR",         'IR',        'irMode'),
    'autofocus': ("Auto Focus", 'autoFocus', 'autoFocus'),
    'autoiris':  ("Auto Iris",  'autoIris',  'autoIris'),
    'agc':       ("AGC",        'AGC',       'AGC'),
    'awb':       ("AWB",        'AWB',       'AWB'),
    'blc':       ("BLC",        'BLC',       'BLC'),
}

# pan/tilt nudge buttons: object_id -> (name, MOVE_FUNCS key)
MOVE_BUTTONS = {
    'pan_left':  ("Pan Left",  'Left'),
    'pan_right': ("Pan Right", 'Right'),
    'tilt_up':   ("Tilt Up",   'Up'),
    'tilt_down': ("Tilt Down", 'Down'),
}

# lens nudge buttons: object_id -> (name, camera method name, direction arg)
LENS_BUTTONS = {
    'zoom_in':    ("Zoom In",    'zoom',  True),
    'zoom_out':   ("Zoom Out",   'zoom',  False),
    'focus_near': ("Focus Near", 'focus', True),
    'focus_far':  ("Focus Far",  'focus', False),
    'iris_open':  ("Iris Open",  'iris',  True),
    'iris_close': ("Iris Close", 'iris',  False),
}

OTHER_BUTTONS = {
    'stop':        "Stop",
    'home':        "Home",
    'zoom_wide':   "Zoom Wide",
    'wiper':       "Wiper",
    'preset_call': "Call Preset",
    'preset_save': "Save Preset",
}

# number object_id -> (name, state key, min, max, step, unit)
NUMBERS = {
    'move_speed': ("Move Speed",     'moveSpeed', 0,   63,  1,   None),
    'nudge':      ("Nudge Duration", 'nudge',     0.1, 5.0, 0.1, "s"),
    'preset_id':  ("Preset ID",      'presetId',  1,   61,  1,   None),
}


class HAMqtt():
    """Exposes an AVUE camera to Home Assistant via MQTT discovery
    """
    def __init__(self, cam, moveFuncs, baseUrl, broker, port=1883, username=None, password=None):
        self.cam = cam
        self.moveFuncs = moveFuncs
        self.baseUrl = baseUrl
        self.broker = broker
        self.port = port
        self.settings = {'moveSpeed': 32, 'nudge': 0.5, 'presetId': 1}
        self._lastState = None

        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="avueptz")
        if username:
            self.client.username_pw_set(username, password)
        self.client.will_set(AVAIL_TOPIC, "offline", retain=True)
        self.client.on_connect = self._onConnect
        self.client.on_connect_fail = self._onConnectFail
        self.client.on_disconnect = self._onDisconnect
        self.client.on_message = self._onMessage

    def start(self):
        self.client.connect_async(self.broker, self.port)
        self.client.loop_start()
        threading.Thread(target=self._stateLoop, daemon=True).start()

    def state(self):
        cam = self.cam
        return {
            'camOn':     cam.camOn,
            'autoFocus': cam.autoFocusMode,
            'autoIris':  cam.autoIrisMode,
            'AGC':       cam.AGCmode,
            'AWB':       cam.AWBmode,
            'BLC':       cam.BLCmode,
            'IR':        cam.IRmode,
            'wiper':     cam.wiperMode,
            **self.settings,
        }

    def publishState(self, force=False):
        state = self.state()
        if force or state != self._lastState:
            self._lastState = state
            self.client.publish(STATE_TOPIC, json.dumps(state), retain=True)

    def _stateLoop(self):
        while True:
            time.sleep(STATE_POLL_SECS)
            if self.client.is_connected():
                self.publishState()

    def _device(self):
        return {
            'identifiers': [BASE],
            'name': "Avue PTZ",
            'manufacturer': "Avue",
            'model': "G50IR-WB36N",
            'configuration_url': self.baseUrl,
        }

    def _publishDiscovery(self):
        def pub(component, objectId, name, **extra):
            config = {
                'name': name,
                'unique_id': f"{BASE}_{objectId}",
                'object_id': f"{BASE}_{objectId}",
                'device': self._device(),
                'availability_topic': AVAIL_TOPIC,
                'command_topic': f"{BASE}/{objectId}/set",
                **extra,
            }
            self.client.publish(f"{DISCOVERY_PREFIX}/{component}/{BASE}/{objectId}/config",
                                json.dumps(config), retain=True)

        for objectId, (name, key, _) in SWITCHES.items():
            pub('switch', objectId, name, state_topic=STATE_TOPIC,
                value_template=f"{{{{ 'ON' if value_json.{key} else 'OFF' }}}}")
        buttons = {**{k: v[0] for k, v in MOVE_BUTTONS.items()},
                   **{k: v[0] for k, v in LENS_BUTTONS.items()},
                   **OTHER_BUTTONS}
        for objectId, name in buttons.items():
            pub('button', objectId, name)
        for objectId, (name, key, lo, hi, step, unit) in NUMBERS.items():
            extra = {'state_topic': STATE_TOPIC, 'value_template': f"{{{{ value_json.{key} }}}}",
                     'min': lo, 'max': hi, 'step': step, 'mode': 'box'}
            if unit:
                extra['unit_of_measurement'] = unit
            pub('number', objectId, name, entity_category='config', **extra)

    def _onConnect(self, client, userdata, flags, reasonCode, properties):
        if reasonCode.is_failure:
            logging.error(f"MQTT: connect to {self.broker} failed: {reasonCode}")
            return
        logging.info(f"MQTT: connected to {self.broker}")
        client.publish(AVAIL_TOPIC, "online", retain=True)
        self._publishDiscovery()
        client.subscribe(f"{BASE}/+/set")
        self.publishState(force=True)

    def _onConnectFail(self, client, userdata):
        logging.warning(f"MQTT: cannot reach broker {self.broker}:{self.port}, retrying")

    def _onDisconnect(self, client, userdata, flags, reasonCode, properties):
        logging.warning(f"MQTT: disconnected from {self.broker}: {reasonCode}, retrying")

    def _onMessage(self, client, userdata, msg):
        objectId = msg.topic.split('/')[1]
        payload = msg.payload.decode(errors='replace').strip()
        logging.debug(f"MQTT: {objectId} <- {payload}")
        try:
            self._handle(objectId, payload)
        except Exception as ex:
            logging.error(f"MQTT: command '{objectId}' ({payload}) failed: {ex}")
        self.publishState()

    def _nudge(self, start):
        def run():
            try:
                start()
                time.sleep(self.settings['nudge'])
            finally:
                self.cam.stop()
        threading.Thread(target=run, daemon=True).start()

    def _handle(self, objectId, payload):
        cam = self.cam
        if objectId in SWITCHES:
            getattr(cam, SWITCHES[objectId][2])(payload == "ON")
        elif objectId in MOVE_BUTTONS:
            func = self.moveFuncs[MOVE_BUTTONS[objectId][1]]
            self._nudge(lambda: func(self.settings['moveSpeed']))
        elif objectId in LENS_BUTTONS:
            _, method, direction = LENS_BUTTONS[objectId]
            if method == 'iris':
                self._nudge(lambda: cam.iris(direction))
            else:
                self._nudge(lambda: getattr(cam, method)(direction, LENS_SPEED))
        elif objectId in NUMBERS:
            _, key, lo, hi, _, _ = NUMBERS[objectId]
            value = min(max(float(payload), lo), hi)
            self.settings[key] = value if key == 'nudge' else int(value)
        elif objectId == 'stop':
            cam.stop()
        elif objectId == 'home':
            cam.home()
        elif objectId == 'wiper':
            cam.wiper()
        elif objectId == 'zoom_wide':
            def doZoom():
                cam.zoom(False, LENS_SPEED)
                time.sleep(ZOOM_WIDE_SECS)
                cam.stop()
            threading.Thread(target=doZoom, daemon=True).start()
        elif objectId == 'preset_call':
            cam.preset("Call", self.settings['presetId'])
        elif objectId == 'preset_save':
            cam.preset("Set", self.settings['presetId'])
        else:
            logging.warning(f"MQTT: unknown command topic '{objectId}'")
