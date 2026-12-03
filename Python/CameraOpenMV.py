# -*- coding: utf-8 -*-
"""Collegamento USB con UNA telecamera OpenMV (script smiley_openmv_usb sulla camera).

Protocollo: header "<4sBL" = firma b'OMV1', tipo (1 byte), lunghezza payload (uint32),
poi il payload. Tipi dalla camera: R = risultato faccina (testo), S = stato,
F = frame JPEG a colori, L = log/errori. Comandi verso la camera: START, STOP,
STATUS, SNAP (testo terminato da newline).

Un thread legge la porta e mette i messaggi in una coda: il programma principale
non resta mai bloccato in attesa della camera.
"""
import queue
import struct
import threading
import time
from collections import namedtuple

try:
    import serial
    import serial.tools.list_ports as _lp
except ImportError:          # pyserial non installato: la camera risulta non disponibile
    serial = None
    _lp = None

MAGIC = b"OMV1"
HDR = struct.Struct("<4sBL")
MAX_PAYLOAD = 2_000_000

T_RESULT, T_STATUS, T_FRAME, T_LOG = ord("R"), ord("S"), ord("F"), ord("L")

Evento = namedtuple("Evento", "tipo payload t")


class CameraOpenMV:
    def __init__(self, lato, porta=None, log=print):
        self.lato = lato                 # "fronte" / "destra" / "retro" / "sinistra"
        self.porta = porta
        self.log = log
        self.ser = None
        self.connessa = False
        self.eventi = queue.Queue()
        self._buf = bytearray()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None

    # ------------------------------------------------------------ porte
    @staticmethod
    def porte_openmv():
        """Porte seriali che sembrano una OpenMV (VID/PID 1209:ABD1 o nome 'OpenMV')."""
        if _lp is None:
            return []
        out = []
        for p in _lp.comports():
            desc = ("%s %s" % (p.description or "", p.manufacturer or "")).lower()
            if "openmv" in desc or (p.vid, p.pid) == (0x1209, 0xABD1):
                out.append(p.device)
        return sorted(out)

    # ----------------------------------------------------- apri / chiudi
    def apri(self):
        if serial is None:
            raise OSError("pyserial non installato (pip install pyserial)")
        if not self.porta:
            raise OSError("porta non specificata / OpenMV non trovata")
        self.ser = serial.Serial(self.porta, 115200, timeout=0.05)
        self.ser.dtr = True
        self.connessa = True
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def chiudi(self):
        if self.connessa:
            self.comando("STOP")
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
        try:
            if self.ser is not None:
                self.ser.close()
        except Exception:
            pass
        self.connessa = False

    # ----------------------------------------------------------- comandi
    def comando(self, nome):
        if not self.connessa:
            return False
        try:
            with self._lock:
                self.ser.write(nome.strip().upper().encode() + b"\n")
            return True
        except Exception as e:
            self.log("[camera %s] errore scrittura: %s" % (self.lato, e))
            self.connessa = False
            return False

    def start(self):  return self.comando("START")
    def stop(self):   return self.comando("STOP")
    def status(self): return self.comando("STATUS")
    def snap(self):   return self.comando("SNAP")

    # ------------------------------------------------------------- eventi
    def svuota(self):
        """Butta via i messaggi vecchi (es. frame arrivati dopo uno STOP)."""
        try:
            while True:
                self.eventi.get_nowait()
        except queue.Empty:
            pass

    def prossimo(self, timeout=0.05):
        try:
            return self.eventi.get(timeout=timeout)
        except queue.Empty:
            return None

    # ------------------------------------------------------ thread lettura
    def _loop(self):
        while not self._stop.is_set():
            try:
                data = self.ser.read(self.ser.in_waiting or 1)
            except Exception as e:
                self.log("[camera %s] porta persa: %s" % (self.lato, e))
                self.connessa = False
                return
            if data:
                self._buf += data
            while True:
                msg = self._estrai()
                if msg is None:
                    break
                t, payload = msg
                if t == T_LOG:
                    self.log("[camera %s] %s" % (self.lato, payload.decode(errors="replace")))
                else:
                    self.eventi.put(Evento(t, payload, time.time()))

    def _estrai(self):
        """Estrae un messaggio completo dal buffer (risincronizza sulla firma)."""
        while True:
            i = self._buf.find(MAGIC)
            if i < 0:
                del self._buf[:-3]
                return None
            if i > 0:
                del self._buf[:i]
            if len(self._buf) < HDR.size:
                return None
            _, t, n = HDR.unpack_from(self._buf)
            if n > MAX_PAYLOAD:
                del self._buf[:1]
                continue
            if len(self._buf) < HDR.size + n:
                return None
            payload = bytes(self._buf[HDR.size:HDR.size + n])
            del self._buf[:HDR.size + n]
            return t, payload
