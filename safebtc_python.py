import socket
import time
import threading
import requests
import qrcode
import numpy as np
import os
import subprocess
from dotenv import load_dotenv
from PIL import Image

load_dotenv()

HOST = '0.0.0.0'
PORT = 12345
ESP_IP = os.getenv("ESP_IP")
ESP_PORT = 23456
QR_FILENAME = "lightning_invoice.png"

class LNBits:
    def __init__(self):
        self.counter_active = False
        self.current_amount = 0
        self.counter_thread = None
        self.lnbits_url = os.getenv("LNBITS_URL")
        self.headers = {
            "X-Api-Key": os.getenv("X_API_KEY"),
            "Content-Type": "application/json"
        }
        
        self.reverse_swap_config = {
            "api_key": os.getenv("API_KEY"),
            "wallet_id": os.getenv("WALLET_ID"),
            "min_balance": 26000,
            "send_amount": 25000,
            "electrum_wallet_path": os.getenv("ELECTRUM_WALLET_PATH"),
            "electrum_cmd": os.getenv("ELECTRUM_WALLET_CMD")
        }

    def start_counter(self):
        if self.counter_active:
            return
        def run():
            print("Counter started")
            self.current_amount = 0
            self.counter_active = True
            next_tick = time.time() + 5
            while self.counter_active:
                if time.time() >= next_tick:
                    self.current_amount += 2
                    print(f"\rCount: {self.current_amount} sats", end="")
                    next_tick = time.time() + 5
                time.sleep(0.1)
            print(f"\nCounter stopped. Total: {self.current_amount} sats")
        self.counter_thread = threading.Thread(target=run, daemon=True)
        self.counter_thread.start()

    def stop_counter(self):
        self.counter_active = False
        if self.counter_thread:
            self.counter_thread.join()
        return self.current_amount

    def create_invoice(self, amount_sats, memo="", expiry=3600):
        if amount_sats < 1:
            print("Error: Amount must be at least 1 satoshi")
            return None
        invoice_data = {
            "out": False,
            "amount": amount_sats,
            "memo": memo,
            "expiry": expiry,
            "unit": "sat"
        }
        try:
            response = requests.post(
                f"{self.lnbits_url}/api/v1/payments",
                json=invoice_data,
                headers=self.headers
            )
            response.raise_for_status()
            invoice = response.json()
            invoice["created_at"] = time.time()
            return invoice
        except requests.exceptions.RequestException as e:
            print(f"Error creating invoice: {e}")
            return None

    def generate_qr_code(self, invoice_str, filename=QR_FILENAME, size=200):
        if not invoice_str:
            return False
        try:
            if os.path.exists(filename):
                os.remove(filename)
            qr = qrcode.QRCode(
                version=1,
                error_correction=qrcode.constants.ERROR_CORRECT_L,
                box_size=10,
                border=4,
            )
            qr.add_data(invoice_str.upper())
            qr.make(fit=True)
            img = qr.make_image(fill_color="black", back_color="white")
            img = img.resize((size, size))
            img.save(filename)
            print(f"QR code saved: {filename}")
            return True
        except Exception as e:
            print(f"Error generating QR code: {e}")
            return False

    def send_bitmap_to_esp(self, image_path, ip, port):
        try:
            img = Image.open(image_path).convert('1')
            width, height = img.size
            pixels = np.array(img)

            print(f"Preparing to send {width}x{height} image")

            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(10.0)
                s.connect((ip, port))

                ready = s.recv(1024)
                if b"ESP_READY" not in ready:
                    raise Exception("ESP not ready")
                print("ESP is ready")

                header = bytearray()
                header.extend(0xABCD1234.to_bytes(4, 'big'))
                header.extend(width.to_bytes(2, 'big'))
                header.extend(height.to_bytes(2, 'big'))
                s.sendall(header)
                print("Header sent")

                time.sleep(0.1)

                for y in range(height):
                    row_data = bytearray()
                    for x in range(0, width, 8):
                        byte = 0
                        for b in range(8):
                            if x + b < width:
                                pixel = 0 if pixels[y, x + b] else 1
                                byte |= (pixel << (7 - b))
                        row_data.append(byte)
                    s.sendall(row_data)

                ack = s.recv(1024)
                if b"ACK:BITMAP_RECEIVED" not in ack:
                    raise Exception("ESP did not acknowledge bitmap")
                print("Bitmap sent and acknowledged")
                return True
        except Exception as e:
            print(f"Error sending bitmap: {e}")
            return False

    def check_payment(self, payment_hash, original_amount):
        url = f"{self.lnbits_url}/api/v1/payments/{payment_hash}"
        print("Waiting for payment")
        start_time = time.time()
        
        while True:
            try:
                r = requests.get(url, headers=self.headers)
                data = r.json()
                
                if r.status_code == 200:
                    if data.get("paid"):
                        print("\nPayment received")
                        self.check_balance_and_swap()
                        return True
                    
                    expiry = data.get("expiry", 3600)
                    created_time = data.get("created_at", start_time)
                    elapsed = time.time() - created_time
                    
                    if elapsed > expiry:
                        print("\nInvoice expired, generating new one")
                        new_invoice = self.create_invoice(original_amount)
                        if new_invoice and new_invoice.get("bolt11"):
                            if self.generate_qr_code(new_invoice["bolt11"]):
                                if self.send_bitmap_to_esp(QR_FILENAME, ESP_IP, ESP_PORT):
                                    send_command_to_esp(ESP_IP, ESP_PORT, "SHOW_QR")
                                    return self.check_payment(new_invoice["payment_hash"], original_amount)
                        return False
                    
                print(".", end="", flush=True)
                time.sleep(3)
                
            except requests.exceptions.RequestException:
                print("!", end="", flush=True)
                time.sleep(3)

    def get_lnbits_balance(self):
        try:
            wallet_url = f"{self.lnbits_url}/api/v1/wallet"
            headers = {
                "X-Api-Key": self.reverse_swap_config["api_key"],
                "Content-type": "application/json"
            }
            response = requests.get(wallet_url, headers=headers)
            response.raise_for_status()
            balance = response.json().get("balance", 0)
            balance_sat = balance // 1000
            return balance_sat
        except Exception as e:
            print(f"Error getting LNbits balance: {e}")
            return 0

    def get_or_create_receive_address(self):
        try:
            result = subprocess.run(
                [self.reverse_swap_config["electrum_cmd"], 
                 "--wallet", self.reverse_swap_config["electrum_wallet_path"], 
                 "getunusedaddress"],
                capture_output=True,
                text=True
            )

            if result.returncode == 0 and result.stdout.strip():
                return result.stdout.strip()
            else:
                print("No unused address found, creating new one")

                result = subprocess.run(
                    [self.reverse_swap_config["electrum_cmd"], 
                     "--wallet", self.reverse_swap_config["electrum_wallet_path"], 
                     "createnewaddress"],
                    capture_output=True,
                    text=True
                )

                if result.returncode == 0:
                    return result.stdout.strip()
                else:
                    raise Exception(result.stderr)

        except Exception as e:
            print(f"Error getting or creating Electrum address: {e}")
            return None

    def create_boltz_reverse_swap(self, address, amount=25000):
        url = f"{self.lnbits_url}/boltz/api/v1/swap/reverse"
        headers = {
            "X-Api-Key": self.reverse_swap_config["api_key"],
            "Content-type": "application/json"
        }
        payload = {
            "wallet": self.reverse_swap_config["wallet_id"],
            "onchain_address": address,
            "amount": amount,
            "instant_settlement": True,
            "feerate": False
        }

        try:
            response = requests.post(url, headers=headers, json=payload)
            response.raise_for_status()
            return response.json()
        except requests.HTTPError as http_err:
            print(f"HTTP error creating Boltz swap: {http_err.response.text}")
        except Exception as err:
            print(f"Error creating Boltz swap: {err}")
        
        return None

    def check_balance_and_swap(self):
        print("Checking LNbits balance")
        balance = self.get_lnbits_balance()
        print(f"Current LNbits balance: {balance} sats")

        if balance < self.reverse_swap_config["min_balance"]:
            print(f"Balance below {self.reverse_swap_config['min_balance']} sats. No action taken.")
            return

        print("Getting Electrum address")
        new_address = self.get_or_create_receive_address()
        if not new_address:
            print("Failed to generate Electrum address")
            return

        print(f"New Electrum address: {new_address}")
        print(f"Initiating Boltz swap for {self.reverse_swap_config['send_amount']} sats")

        swap_result = self.create_boltz_reverse_swap(new_address, self.reverse_swap_config["send_amount"])
        if swap_result:
            print("Boltz swap successfully created:")
            print(swap_result)
        else:
            print("Failed to initiate Boltz swap")

def send_command_to_esp(ip, port, command):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(5.0)
            s.connect((ip, port))
            s.sendall((f"C:{command}\n").encode())
            print(f"Sent to ESP: C:{command}")
            ack = s.recv(1024)
            print(f"ESP replied: {ack.decode().strip()}")
    except Exception as e:
        print(f"Error sending command to ESP: {e}")

def handle_client(conn, addr, lnbits):
    print(f"\nConnection from {addr}")
    try:
        data = conn.recv(1024).decode().strip()
        print(f"Received: '{data}'")

        if data == "START":
            lnbits.start_counter()
            conn.sendall(b"ACK:START\n")
        elif data == "STOP":
            amount = lnbits.stop_counter()
            invoice = lnbits.create_invoice(amount)

            if invoice and invoice.get("bolt11"):
                if lnbits.generate_qr_code(invoice["bolt11"]):
                    if lnbits.send_bitmap_to_esp(QR_FILENAME, ESP_IP, ESP_PORT):
                        send_command_to_esp(ESP_IP, ESP_PORT, "PING")
                        send_command_to_esp(ESP_IP, ESP_PORT, "SHOW_QR")
                        if lnbits.check_payment(invoice["payment_hash"], amount):
                            send_command_to_esp(ESP_IP, ESP_PORT, "UNLOCK")
            conn.sendall(b"ACK:STOP\n")
        else:
            conn.sendall(b"ERR:UNKNOWN_CMD\n")
    except Exception as e:
        print(f"Error handling client: {e}")
    finally:
        conn.close()

def main():
    lnbits = LNBits()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((HOST, PORT))
        server.listen()
        print(f"Server running on {HOST}:{PORT}")

        while True:
            conn, addr = server.accept()
            threading.Thread(target=handle_client, args=(conn, addr, lnbits)).start()

if __name__ == "__main__":
    main()