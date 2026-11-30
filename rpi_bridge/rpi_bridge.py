#!/usr/bin/env python3
"""TCP-to-serial bridge for the StepperBoard (runs on the Raspberry Pi).

Forwards bytes unchanged in both directions between one TCP client (the EMC-3D application)
and the StepperBoard's USB serial port. The CRC32 framing is handled by the application, so
the bridge never looks at the data. A new client replaces the previous one.

    pip install pyserial
    python3 rpi_bridge.py --serial /dev/ttyACM0 --port 5555

The StepperBoard is a USB CDC device; the baud rate is ignored by the board.
"""
import argparse
import logging
import socket
import threading
import time

import serial

log = logging.getLogger("rpi_bridge")


class Bridge:
    def __init__(self, serial_port: str, baud: int):
        self.serial_port, self.baud = serial_port, baud
        self.ser: serial.Serial | None = None
        self.client: socket.socket | None = None
        self.lock = threading.Lock()

    def open_serial(self) -> None:
        while True:
            try:
                self.ser = serial.Serial(self.serial_port, self.baud, timeout=0.2)
                log.info("Serial port %s open", self.serial_port)
                return
            except serial.SerialException as exc:
                log.warning("Cannot open %s: %s (retrying)", self.serial_port, exc)
                time.sleep(2)

    def serial_to_tcp(self) -> None:
        while True:
            try:
                data = self.ser.read(256)
            except (serial.SerialException, OSError) as exc:
                log.error("Serial read failed: %s", exc)
                self.open_serial()
                continue
            if data:
                with self.lock:
                    c = self.client
                if c is not None:
                    try:
                        c.sendall(data)
                    except OSError:
                        pass

    def serve(self, host: str, port: int) -> None:
        self.open_serial()
        threading.Thread(target=self.serial_to_tcp, daemon=True).start()
        srv = socket.socket()
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((host, port))
        srv.listen(1)
        log.info("Listening on %s:%d", host, port)
        while True:
            conn, addr = srv.accept()
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            log.info("Client connected: %s:%d", *addr)
            with self.lock:
                old, self.client = self.client, conn
            if old is not None:
                try:
                    old.close()
                except OSError:
                    pass
            threading.Thread(target=self.tcp_to_serial, args=(conn,), daemon=True).start()

    def tcp_to_serial(self, conn: socket.socket) -> None:
        try:
            while True:
                data = conn.recv(256)
                if not data:
                    break
                try:
                    self.ser.write(data)
                except (serial.SerialException, OSError) as exc:
                    log.error("Serial write failed: %s", exc)
        except OSError:
            pass
        finally:
            with self.lock:
                if self.client is conn:
                    self.client = None
            conn.close()
            log.info("Client disconnected")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--serial", default="/dev/ttyACM0", help="serial device of the StepperBoard")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=5555)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    Bridge(args.serial, args.baud).serve(args.host, args.port)


if __name__ == "__main__":
    main()
