#!/usr/bin/env python3

import aiohttp
import asyncio
import json
import time
import socket
from datetime import datetime
from collections import deque
from decimal import Decimal, getcontext
import discord
import builtins  # for safe printing inside log()

# ---------- Logging ----------
def log(msg: str):
    """Print message with system timestamp (local system time)."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    builtins.print(f"[{now}] {msg}", flush=True)

# ---------- Precision ----------
getcontext().prec = 12

# ---------- Config ----------
CONFIG_FILE = "config.json"

with open(CONFIG_FILE, "r") as f:
    config = json.load(f)

DISCORD_TOKEN = config["discord_token"]
DISCORD_USER_ID = config["discord_user_id"]

CHECK_INTERVAL = config.get("check_interval", 10)
SUDDEN_CHANGE_THRESHOLD = Decimal(str(config.get("sudden_change_threshold_percent", 1.0)))
SUDDEN_CHANGE_WINDOW = config.get("sudden_change_window_seconds", 60)
SUDDEN_CHANGE_COOLDOWN = 30  # seconds

# Load cryptocurrency configurations
CRYPTOCURRENCIES = config.get("cryptocurrencies", [])
if not CRYPTOCURRENCIES:
    raise ValueError("No cryptocurrencies configured in config.json")

def save_config():
    """Save the current config with updated thresholds to disk."""
    try:
        with open(CONFIG_FILE, "w") as f:
            json.dump(config, f, indent=2)
        log("[CONFIG] Saved updated thresholds to config.json")
    except Exception as e:
        log(f"[CONFIG] Failed to save config: {e}")

# ---------- State ----------
monitoring_started = False

# Store state per cryptocurrency symbol
crypto_states = {}
for crypto in CRYPTOCURRENCIES:
    symbol = crypto["symbol"]
    crypto_states[symbol] = {
        "alert_state": {"above": False, "below": False},
        "last_sudden_alert_time": 0,
        "price_history": deque(),
        "current_above": Decimal(str(crypto["threshold_above"])),
        "current_below": Decimal(str(crypto["threshold_below"])),
        "ladder_step_usd": Decimal(str(crypto.get("ladder_step_usd", 50))),
        "last_summary_hour_minute": None,
        "config_ref": crypto  # Reference to the config dict for persistence
    }

# ---------- Connectivity helpers ----------
def internet_ok() -> bool:
    """
    Fast check for WAN availability & routing/DNS health.
    Tries TCP connect to 8.8.8.8:53 (no data sent).
    """
    try:
        sock = socket.create_connection(("8.8.8.8", 53), timeout=2)
        sock.close()
        return True
    except OSError:
        return False

# ---------- Formatting ----------
def format_price(p: Decimal):
    return f"{p:.8f}".rstrip("0").rstrip(".") if p < 1 else f"{p:.2f}"

def should_send_summary(state: dict):
    now = datetime.now()
    if now.minute not in [0, 30]:
        return False
    current_mark = (now.hour, now.minute)
    if current_mark != state["last_summary_hour_minute"]:
        state["last_summary_hour_minute"] = current_mark
        return True
    return False

def detect_sudden_swing(price: Decimal, state: dict):
    current_time = time.time()
    price_history = state["price_history"]

    # keep window
    while price_history and (current_time - price_history[0][0]) > SUDDEN_CHANGE_WINDOW:
        price_history.popleft()

    price_history.append((current_time, price))
    if len(price_history) < 2:
        return None

    min_entry = min(price_history, key=lambda x: x[1])
    max_entry = max(price_history, key=lambda x: x[1])
    min_time, min_price = min_entry
    max_time, max_price = max_entry

    if max_price == min_price:
        return None

    percent_up = ((max_price - min_price) / min_price * Decimal("100")).quantize(Decimal("0.01"))
    percent_down = ((max_price - min_price) / max_price * Decimal("100")).quantize(Decimal("0.01"))

    if percent_up < SUDDEN_CHANGE_THRESHOLD:
        return None

    if price == max_price:
        direction = "up"
        change = percent_up
        start_price = min_price
        end_price = max_price
        start_time = min_time
        end_time = max_time
    elif price == min_price:
        direction = "down"
        change = percent_down
        start_price = max_price
        end_price = min_price
        start_time = max_time
        end_time = min_time
    else:
        return None

    return {
        "direction": direction,
        "change": change,
        "start_price": start_price,
        "end_price": end_price,
        "duration": abs(end_time - start_time),
        "start_time": datetime.fromtimestamp(min(start_time, end_time)).strftime("%H:%M:%S"),
        "end_time": datetime.fromtimestamp(max(start_time, end_time)).strftime("%H:%M:%S"),
        "current": price
    }

# ---------- HTTP client (resilient) ----------
class HttpClient:
    def __init__(self):
        self.session: aiohttp.ClientSession | None = None
        self.timeout = aiohttp.ClientTimeout(total=5)

    async def ensure_session(self):
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession(timeout=self.timeout)

    async def close(self):
        if self.session and not self.session.closed:
            await self.session.close()
        self.session = None

    async def get_json(self, url: str):
        await self.ensure_session()
        try:
            async with self.session.get(url) as resp:
                resp.raise_for_status()
                return await resp.json()
        except Exception as e:
            # In case of network errors after WAN drops, kill session so it will be rebuilt.
            log(f"[HTTP] Error: {e} (resetting session)")
            await self.close()
            raise

http = HttpClient()

async def get_price(symbol: str):
    # Binance REST price endpoint (spot)
    url = f"https://api.binance.com/api/v3/ticker/price?symbol={symbol}"
    data = await http.get_json(url)
    return Decimal(data["price"])

# ---------- Discord Bot ----------
class BTCAlertBot(discord.Client):
    async def on_ready(self):
        global monitoring_started
        log(f"[DISCORD] Logged in as {self.user} (id={self.user.id})")
        if not monitoring_started:
            monitoring_started = True
            # Kick off a monitor loop for each cryptocurrency
            for crypto in CRYPTOCURRENCIES:
                symbol = crypto["symbol"]
                log(f"[INFO] Starting monitor for {symbol}")
                asyncio.create_task(self.monitor_price(symbol))
        else:
            log("[INFO] monitor_price() already running — skipping.")

    async def on_disconnect(self):
        # Called by discord.py when the websocket disconnects.
        log("[DISCORD] WebSocket disconnected; discord.py will try to reconnect automatically.")

    async def send_discord_alert(self, message: str):
        try:
            user = await self.fetch_user(DISCORD_USER_ID)
            if user:
                await user.send(message)
                log(f"[DISCORD DM] Sent: {message}")
            else:
                log("[DISCORD] User not found.")
        except Exception as e:
            log(f"[DISCORD] Failed to send DM: {e}")

    async def monitor_price(self, symbol: str):
        state = crypto_states[symbol]
        alert_state = state["alert_state"]
        current_above = state["current_above"]
        current_below = state["current_below"]
        ladder_step_usd = state["ladder_step_usd"]

        backoff = 2  # seconds; grows on repeated failures while WAN is down
        while True:
            try:
                # Pause gracefully if WAN seems down (PPPoE drop / VPN renegotiation)
                if not internet_ok():
                    log(f"[NET][{symbol}] Internet unavailable. Waiting for reconnect...")
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 30)
                    continue

                # WAN looks good → reset backoff and ensure fresh session
                if backoff != 2:
                    log(f"[NET][{symbol}] Internet restored. Resuming normal operations.")
                backoff = 2

                price = await get_price(symbol)
                log(f"[INFO][{symbol}] price: ${format_price(price)} | "
                    f"Above:{format_price(current_above)} Below:{format_price(current_below)}")

                # ---------- Laddered Threshold Alerts ----------
                # ABOVE ladder: trigger once per crossing; after trigger, raise the bar by LADDER_STEP_USD.
                if price >= current_above and not alert_state["above"]:
                    await self.send_discord_alert(
                        f"🔔 [{symbol}] Crossed ABOVE "
                        f"${format_price(current_above)} — Now ${format_price(price)}\n"
                        f"➡️ New ABOVE threshold set to ${format_price(current_above + ladder_step_usd)}"
                    )
                    alert_state["above"] = True
                    current_above += ladder_step_usd  # ladder up by step
                    state["current_above"] = current_above
                    # Update config and save to disk
                    state["config_ref"]["threshold_above"] = float(current_above)
                    save_config()
                elif price < current_above:
                    # reset so the next re-cross can trigger again
                    alert_state["above"] = False

                # BELOW ladder: trigger once per crossing; after trigger, lower the bar by LADDER_STEP_USD.
                if price <= current_below and not alert_state["below"]:
                    await self.send_discord_alert(
                        f"🔻 [{symbol}] Crossed BELOW "
                        f"${format_price(current_below)} — Now ${format_price(price)}\n"
                        f"⬇️ New BELOW threshold set to ${format_price(current_below - ladder_step_usd)}"
                    )
                    alert_state["below"] = True
                    current_below -= ladder_step_usd  # ladder down by step
                    state["current_below"] = current_below
                    # Update config and save to disk
                    state["config_ref"]["threshold_below"] = float(current_below)
                    save_config()
                elif price > current_below:
                    # reset so the next re-cross can trigger again
                    alert_state["below"] = False

                # ---------- Periodic summaries ----------
                if should_send_summary(state):
                    now_str = datetime.now().strftime("%H:%M")
                    await self.send_discord_alert(
                        f"⏰ [{symbol}] Price Update ({now_str}): ${format_price(price)}\n"
                        f"🎯 Above:{format_price(current_above)} | Below:{format_price(current_below)} "
                        f"(Step ${format_price(ladder_step_usd)})"
                    )

                # ---------- Sudden swing detection ----------
                swing = detect_sudden_swing(price, state)
                if swing:
                    now_ts = time.time()
                    last_sudden_alert_time = state["last_sudden_alert_time"]
                    if now_ts - last_sudden_alert_time >= SUDDEN_CHANGE_COOLDOWN:
                        direction_emoji = "⬆️" if swing["direction"] == "up" else "⬇️"
                        label = "Surge" if swing["direction"] == "up" else "Drop"
                        await self.send_discord_alert(
                            f"⚡ [{symbol}] Sudden {label} Detected!\n"
                            f"{direction_emoji} {swing['change']}% from "
                            f"${format_price(swing['start_price'])} → ${format_price(swing['end_price'])}\n"
                            f"⏱️ Swing duration: {int(swing['duration'])}s\n"
                            f"🕒 From {swing['start_time']} to {swing['end_time']}\n"
                            f"Current: ${format_price(swing['current'])}"
                        )
                        state["last_sudden_alert_time"] = now_ts
                        state["price_history"].clear()
                    else:
                        log(f"[INFO][{symbol}] Swing detected but still in cooldown.")

            except Exception as e:
                log(f"[ERROR][{symbol}] Loop error: {e}")
                # brief pause then continue; session already reset by HttpClient on error
                await asyncio.sleep(2)

            await asyncio.sleep(CHECK_INTERVAL)

# ---------- Runner with auto-reconnect ----------
async def run_bot_forever():
    intents = discord.Intents.default()
    bot = BTCAlertBot(intents=intents)

    # discord.Client.start() returns only when the client stops; we loop to auto-restart
    while True:
        try:
            log("[RUN] Starting Discord client…")
            await bot.start(DISCORD_TOKEN)
        except (discord.ConnectionClosed, discord.GatewayNotFound, discord.HTTPException) as e:
            log(f"[RUN] Discord connection lost: {e}. Restarting in 10s…")
            await asyncio.sleep(10)
        except Exception as e:
            log(f"[RUN] Unexpected error: {e}. Restarting in 15s…")
            await asyncio.sleep(15)
        finally:
            # Make sure HTTP session is closed when Discord stops
            await http.close()

if __name__ == "__main__":
    try:
        asyncio.run(run_bot_forever())
    except KeyboardInterrupt:
        log("[EXIT] Keyboard interrupt received. Shutting down…")
