#!/usr/bin/env python3
"""Collegamento USB con la OpenMV (versione semplice, a riga di comando).
pip install pyserial
Comandi da tastiera: start, stop, status, snap, q

Usato anche da target_checker.py (classe OpenMVLink e costanti T_*).
Nel robot si usa invece CameraOpenMV.py, che lavora in un thread.
"""
import os
import struct
import sys
import threading
from datetime import datetime

import serial

PORT = "/dev/ttyACM0"        # controllate con: ls /dev/ttyACM*
OUT_DIR = "frames"           # qui vengono salvati i JPEG ricevuti
MAGIC = b"OMV1"
HDR = struct.Struct("<4sBL")
MAX_PAYLOAD = 2_000_000

T_RESULT, T_STATUS, T_FRAME, T_LOG = ord("R"), ord("S"), ord("F"), ord("L")


class OpenMVLink:
    def __init__(self, port=PORT):
        self.ser = serial.Serial(port, 115200, timeout=0.05)
        self.ser.dtr = True
        self.buf = bytearray()

    def command(self, name):
        self.ser.write(name.strip().upper().encode() + b"\n")

    def start(self):  self.command("START")
    def stop(self):   self.command("STOP")
    def status(self): self.command("STATUS")
    def snap(self):   self.command("SNAP")

    def poll(self):
        """Ritorna (tipo, payload) oppure None se non c'e' ancora un messaggio completo."""
        data = self.ser.read(self.ser.in_waiting or 1)
        if data:
            self.buf += data
        while True:
            i = self.buf.find(MAGIC)
            if i < 0:
                del self.buf[:-3]            # tengo solo un possibile inizio di firma
                return None
            if i > 0:
                del self.buf[:i]             # scarto testo/rumore prima della firma
            if len(self.buf) < HDR.size:
                return None
            _, t, n = HDR.unpack_from(self.buf)
            if n > MAX_PAYLOAD:
                del self.buf[:1]             # header falso: riparto la ricerca
                continue
            if len(self.buf) < HDR.size + n:
                return None
            payload = bytes(self.buf[HDR.size:HDR.size + n])
            del self.buf[:HDR.size + n]
            return t, payload


def keyboard_loop(link, stop_evt):
    for line in sys.stdin:
        cmd = line.strip().lower()
        if cmd in ("q", "quit", "exit"):
            stop_evt.set()
            return
        if cmd in ("start", "stop", "status", "snap"):
            link.command(cmd)
        else:
            print("comandi: start, stop, status, snap, q")


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    link = OpenMVLink(PORT)
    stop_evt = threading.Event()
    threading.Thread(target=keyboard_loop, args=(link, stop_evt), daemon=True).start()
    link.status()
    print("Collegato a", PORT, "- comandi: start, stop, status, snap, q")

    while not stop_evt.is_set():
        msg = link.poll()
        if msg is None:
            continue
        t, payload = msg
        if t == T_RESULT:
            print("RISULTATO:", payload.decode(errors="replace"))
        elif t == T_STATUS:
            print("STATO:", payload.decode(errors="replace"))
        elif t == T_LOG:
            print("LOG:", payload.decode(errors="replace"))
        elif t == T_FRAME:
            name = datetime.now().strftime("frame_%Y%m%d_%H%M%S_%f.jpg")
            path = os.path.join(OUT_DIR, name)
            with open(path, "wb") as f:
                f.write(payload)
            print("FRAME salvato: %s (%d byte)" % (path, len(payload)))
    link.ser.close()


if __name__ == "__main__":
    main()
