# app.py - Sistem Penyiraman Tanaman Otomatis
# M. Habib Annazar | NIM 2420304017
VERSION = "1.0.0"
 
import network, time, json, ubinascii, machine
from machine import Pin, ADC, time_pulse_us
from umqtt.simple import MQTTClient
import config, ota
 
tt, td, ta = time.ticks_ms, time.ticks_diff, time.ticks_add
 
T_TELE = "trjt/uas/%s/telemetry" % config.NIM
T_POMPA = "trjt/uas/%s/pompa" % config.NIM
T_OTA = "trjt/uas/%s/ota" % config.NIM
 
soil = ADC(Pin(config.PIN_SOIL))
soil.atten(ADC.ATTN_11DB)
trig = Pin(config.PIN_TRIG, Pin.OUT)
echo = Pin(config.PIN_ECHO, Pin.IN)
pump = Pin(config.PIN_PUMP, Pin.OUT)
led = Pin(config.PIN_LED, Pin.OUT)
 
remote_active = False
remote_until = 0
ota_req = False
last_tinggi = 0.0
 
 
def set_pump(on):
    pump.value(1 if on == config.PUMP_ACTIVE_HIGH else 0)
 
 
def read_soil():
    s = 0
    for _ in range(10):
        s += soil.read()
    raw = s / 10
    p = (config.SOIL_DRY - raw) * 100 / (config.SOIL_DRY - config.SOIL_WET)
    return round(max(0, min(100, p)), 1)
 
 
def read_jarak():
    v = []
    for _ in range(3):
        trig.off(); time.sleep_us(2)
        trig.on(); time.sleep_us(10)
        trig.off()
        d = time_pulse_us(echo, 1, 30000)
        if d > 0:
            v.append(d / 58.0)
        time.sleep_ms(30)
    if not v:
        return None
    v.sort()
    return v[len(v) // 2]
 
 
def read_tinggi():
    global last_tinggi
    j = read_jarak()
    if j is not None:
        last_tinggi = round(max(0, min(config.SENSOR_HEIGHT_CM,
                                       config.SENSOR_HEIGHT_CM - j)), 1)
    return last_tinggi
 
 
def thresholds(h):
    # (ON jika <, OFF jika >=)
    if h < 10:
        return 65, 75
    if h < 20:
        return 55, 65
    if h < 30:
        return 45, 55
    return 40, 50
 
 
def on_msg(topic, msg):
    global remote_active, remote_until, ota_req
    t = topic.decode()
    m = msg.decode().strip().lower()
    if t == T_POMPA and m in ("on", "1", "true"):
        remote_active = True
        remote_until = ta(tt(), 10000)      # hidup 10 detik
    elif t == T_OTA and m in ("update", "1", "on"):
        ota_req = True
 
 
def wifi_connect(wlan):
    try:
        wlan.disconnect()
    except OSError:
        pass
    time.sleep_ms(300)
    try:
        wlan.connect(config.SSID, config.PASSWORD)
    except OSError as e:
        # state macet: matikan lalu hidupkan ulang WiFi
        print("WiFi reset:", e)
        wlan.active(False)
        time.sleep_ms(500)
        wlan.active(True)
        time.sleep_ms(500)
        try:
            wlan.connect(config.SSID, config.PASSWORD)
        except OSError as e2:
            print("WiFi gagal:", e2)
 
 
def run():
    global remote_active, ota_req
    wlan = network.WLAN(network.STA_IF)
    wlan.active(False)
    time.sleep_ms(500)
    wlan.active(True)
    wifi_connect(wlan)
    cid = b"esp32-" + ubinascii.hexlify(machine.unique_id())
 
    now = tt()
    t_wifi = now
    t_mqtt = ta(now, -3000)
    t_sens = ta(now, -1000)
    t_tele = ta(now, -3000)
    led_t = now
    burst = 0
    client = None
    boot_ota = True
    auto_on = False
    tinggi = 0.0
    lembap = 0.0
    th_on, th_off = thresholds(0)
    set_pump(False)
 
    while True:
        now = tt()
        ok = wlan.isconnected()
 
        # --- WiFi reconnect ---
        if not ok and td(now, t_wifi) >= 15000:
            t_wifi = now
            wifi_connect(wlan)
 
        # --- OTA (saat boot & lewat perintah MQTT) ---
        if ok and (boot_ota or ota_req):
            boot_ota = False
            ota_req = False
            ota.update()
 
        # --- MQTT connect ---
        if ok and client is None and td(now, t_mqtt) >= 3000:
            t_mqtt = now
            try:
                c = MQTTClient(cid, config.BROKER, config.PORT, keepalive=30)
                c.set_callback(on_msg)
                c.connect()
                c.subscribe(T_POMPA)
                c.subscribe(T_OTA)
                client = c
                print("MQTT terhubung")
            except OSError as e:
                print("MQTT gagal:", e)
                client = None
 
        if client:
            try:
                client.check_msg()
            except OSError:
                client = None
 
        # --- Baca sensor tiap 1 detik + logika pompa otomatis ---
        if td(now, t_sens) >= 1000:
            t_sens = now
            tinggi = read_tinggi()
            lembap = read_soil()
            th_on, th_off = thresholds(tinggi)
            if lembap < th_on:
                auto_on = True
            elif lembap >= th_off:
                auto_on = False
 
        # --- Pompa: remote (10 detik) menimpa logika otomatis ---
        if remote_active and td(now, remote_until) >= 0:
            remote_active = False
        pump_on = True if remote_active else auto_on
        set_pump(pump_on)
 
        # --- Telemetri tiap 3 detik ---
        if client and td(now, t_tele) >= 3000:
            t_tele = now
            data = {"tinggi": tinggi, "kelembapan": lembap,
                    "pompa": 1 if pump_on else 0,
                    "th_on": th_on, "th_off": th_off, "versi": VERSION}
            try:
                client.publish(T_TELE, json.dumps(data))
                print(data)
                burst = 8                    # 4x kedip, interval 0,25 s
                led.off()
                led_t = now
            except OSError:
                client = None
 
        # --- LED indikator ---
        if not ok:
            if td(now, led_t) >= 200:
                led.value(not led.value()); led_t = now
        elif remote_active:
            led.on(); burst = 0
        elif burst > 0:
            if td(now, led_t) >= 250:
                led.value(not led.value()); led_t = now; burst -= 1
        else:
            if td(now, led_t) >= 1000:
                led.value(not led.value()); led_t = now
 
        time.sleep_ms(10)
