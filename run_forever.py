import time
import subprocess

while True:
    try:
        subprocess.run(["python", "crypto_dc_bot.py"])
    except Exception as e:
        print(f"[Supervisor] Crashed: {e}")
    print("[Supervisor] Restarting in 5 seconds...")
    time.sleep(5)
