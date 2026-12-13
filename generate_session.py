"""Run ONLY in your own interactive terminal, never on Railway."""
import asyncio
import os
import sys

from dotenv import load_dotenv
from telethon import TelegramClient, errors
from telethon.sessions import StringSession


async def main():
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise SystemExit('Use a private interactive terminal on your own computer.')
    load_dotenv()
    api_id = int(os.getenv('API_ID', '0'))
    api_hash = os.getenv('API_HASH', '').strip()
    phone = os.getenv('PHONE', '').strip()
    if not all((api_id, api_hash, phone)):
        raise SystemExit('Set API_ID, API_HASH and PHONE in your local .env first.')
    client = TelegramClient(StringSession(), api_id, api_hash, flood_sleep_threshold=0)
    try:
        await client.start(phone=phone, max_attempts=1)
        print('\nCopy the following value into Railway Variables > TELEGRAM_SESSION.\n'
              'Keep it private; it grants access to your Telegram account.\n')
        print(client.session.save())
    except errors.FloodWaitError as exc:
        print(f'Telegram rate limit: wait at least {exc.seconds} seconds before trying again.')
    finally:
        await client.disconnect()


if __name__ == '__main__':
    asyncio.run(main())
