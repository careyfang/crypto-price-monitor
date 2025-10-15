# Crypto Price Monitor Bot

A Python Discord bot that monitors cryptocurrency prices on Binance and sends alerts via Discord DM.

## Features

- **Multi-cryptocurrency monitoring** - Track multiple cryptocurrencies simultaneously
- **Laddered threshold alerts** - Dynamic thresholds that adjust after each crossing
- **Sudden swing detection** - Get notified of rapid price changes
- **Periodic updates** - Receive price summaries every 30 minutes
- **Persistent thresholds** - Threshold changes are saved and persist across restarts
- **Network resilience** - Handles internet disconnections gracefully

## Configuration

1. Copy `config.example.json` to `config.json`
2. Fill in your credentials:
   - `discord_token` - Your Discord bot token
   - `discord_user_id` - Your Discord user ID (numeric)
3. Configure cryptocurrencies to monitor:
   - `symbol` - Binance trading pair (e.g., "BTCUSDT", "ETHUSDT")
   - `threshold_above` - Price level for upward alerts
   - `threshold_below` - Price level for downward alerts
   - `ladder_step_usd` - Amount to adjust thresholds after crossing

## Installation

```bash
pip install discord.py aiohttp
```

## Usage

Run the bot:
```bash
python crypto_dc_bot.py
```

Or use the supervisor script for auto-restart:
```bash
python run_forever.py
```

## How It Works

- Monitors configured cryptocurrencies every 2 seconds (configurable)
- Sends alerts when price crosses above or below thresholds
- After a threshold is crossed, it automatically adjusts by the ladder step amount
- Threshold changes are saved to config.json immediately
- Sends periodic price updates at :00 and :30 minutes past each hour
