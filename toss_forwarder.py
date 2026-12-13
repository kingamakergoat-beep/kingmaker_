"""Railway-safe Telegram toss forwarder (Telethon 1.x)."""
import asyncio
import html
import logging
import os
import re
import sys
import time
from collections import OrderedDict
from datetime import datetime, timezone

MAX_MSG_LEN = 100
DEDUP_EXPIRY_SECS = 300
log = logging.getLogger('toss_forwarder')

_TOSS_PHRASE = re.compile(
    r'WON\s+THE\s+TOSS\s+(?:AND\s+)?(?:DECIDED|CHOSE|OPTED?|ELECTED|CALLED|SELECTED)\s+(?:TO\s+)?',
    re.IGNORECASE,
)
_DECISION = re.compile(r'\b(BAT|BOWL|COURT)\b', re.IGNORECASE)
_TAGS = re.compile(r'[\U000E0000-\U000E007F]')
_NON_TEAM = re.compile(r'[^a-z0-9]')
_TICK_END = re.compile(r'[✔✅✓☑][✔✅✓☑\ufe0f\s]*$')


def parse_toss(text: str, strict: bool = False):
    """Return (dedup key, original-format HTML) or None. No network or disk I/O."""
    if not text or len(_TAGS.sub('', text.strip())) > MAX_MSG_LEN:
        return None
    normal = ' '.join(text.split())
    phrase = _TOSS_PHRASE.search(normal)
    if not phrase or _TOSS_PHRASE.search(normal, phrase.end()):
        return None
    # Only the decision after the toss phrase matters, not a word in a team name.
    decision = _DECISION.search(normal, phrase.end())
    if not decision:
        return None
    team = _NON_TEAM.sub('', normal[:phrase.start()].encode('ascii', 'ignore').decode().lower())
    if not team or (strict and not _TICK_END.search(normal)):
        return None
    # Preserve flags, capitalization, decision wording, and checkmarks.
    clean = ' '.join(normal.replace('*', '').split())
    return f'{team}|{decision.group(1).lower()}', f'<b>{html.escape(clean, quote=False)}</b>'


def is_toss_message(text: str) -> bool:
    return parse_toss(text) is not None


class Dedup:
    """Reserve during send; retain successful keys for five minutes only."""
    def __init__(self, ttl=DEDUP_EXPIRY_SECS, clock=time.monotonic):
        self.ttl = ttl
        self.clock = clock
        self.recent = OrderedDict()
        self.pending = set()

    def reserve(self, key):
        now = self.clock()
        while self.recent:
            oldest = next(iter(self.recent))
            if now - self.recent[oldest] <= self.ttl:
                break
            self.recent.popitem(last=False)
        if key in self.pending or key in self.recent:
            return False
        self.pending.add(key)
        return True

    def finish(self, key, success):
        self.pending.discard(key)
        if success:
            self.recent[key] = self.clock()


class Forwarder:
    def __init__(self, client, target, dedup, strict=False, auth_errors=()):
        self.client = client
        self.target = target
        self.dedup = dedup
        self.strict = strict
        self.auth_errors = auth_errors
        self.auth_failure = False

    async def handle(self, event):
        entered = time.perf_counter()
        received = datetime.now(timezone.utc)
        message = event.message
        result = parse_toss(message.raw_text or '', self.strict)
        if result is None:
            return
        key, formatted = result
        if not self.dedup.reserve(key):
            log.info('Duplicate skipped: %s', key)
            return
        success = False
        try:
            age_ms = None
            if message.date:
                published = message.date
                if published.tzinfo is None:
                    published = published.replace(tzinfo=timezone.utc)
                age_ms = (received - published).total_seconds() * 1000
            send_start = time.perf_counter()
            filter_ms = (send_start - entered) * 1000
            await self.client.send_message(self.target, formatted, parse_mode='html', link_preview=False)
            send_ms = (time.perf_counter() - send_start) * 1000
            success = True
            log.info('SENT | source_age_ms=%s | filter_ms=%.3f | send_ms=%.1f | handler_ms=%.1f | %s',
                     'n/a' if age_ms is None else f'{age_ms:.0f}', filter_ms, send_ms,
                     (time.perf_counter() - entered) * 1000, formatted)
        except self.auth_errors as exc:
            self.auth_failure = True
            log.error('Telegram authorization lost (%s). Generate a new session locally.', type(exc).__name__)
            # Disconnect outside this handler: Telethon cancels handlers on disconnect.
            asyncio.create_task(self.client.disconnect())
        except Exception as exc:
            # Telethon handles its own RPC retries and short flood waits. Do not
            # blindly resend an ambiguous network failure (could duplicate a post).
            log.error('Send failed for %s: %s', key, exc)
        finally:
            self.dedup.finish(key, success)


def channel_ref(value):
    value = value.strip()
    return int(value) if re.fullmatch(r'-?\d+', value) else value


async def resolve_channels(client, source_ref, target_ref):
    """Resolve input peers once; a fresh StringSession may need a dialog scan."""
    from telethon import utils
    refs = [source_ref, target_ref]
    resolved = [None, None]
    for idx, ref in enumerate(refs):
        try:
            resolved[idx] = await client.get_input_entity(ref)
        except ValueError:
            pass
    if any(peer is None for peer in resolved):
        async for dialog in client.iter_dialogs():
            for idx, ref in enumerate(refs):
                if resolved[idx] is not None:
                    continue
                username = getattr(dialog.entity, 'username', None)
                if (isinstance(ref, int) and dialog.id == ref) or (
                    isinstance(ref, str) and username and ref.lstrip('@').lower() == username.lower()
                ):
                    resolved[idx] = dialog.input_entity
            if all(peer is not None for peer in resolved):
                break
    if any(peer is None for peer in resolved):
        missing = ', '.join(str(ref) for ref, peer in zip(refs, resolved) if peer is None)
        raise ValueError(f'Cannot resolve {missing}. Check membership and channel ID/username.')
    if utils.get_peer_id(resolved[0]) == utils.get_peer_id(resolved[1]):
        raise ValueError('Source and target must be different channels.')
    return resolved


def config():
    from dotenv import load_dotenv
    load_dotenv()
    api_id = int(os.getenv('API_ID', '0'))
    api_hash = os.getenv('API_HASH', '').strip()
    session = os.getenv('TELEGRAM_SESSION', '').strip()
    source = os.getenv('SOURCE_CHANNEL', '').strip()
    target = os.getenv('TARGET_CHANNEL', '').strip()
    strict = os.getenv('STRICT_TOSS_FILTER', 'false').lower() in ('1', 'true', 'yes')
    if not all((api_id, api_hash, session, source, target)):
        raise ValueError('Set API_ID, API_HASH, TELEGRAM_SESSION, SOURCE_CHANNEL and TARGET_CHANNEL.')
    return api_id, api_hash, session, channel_ref(source), channel_ref(target), strict


async def main():
    from telethon import TelegramClient, events, errors
    from telethon.sessions import StringSession
    auth_errors = (errors.UnauthorizedError, errors.AuthKeyDuplicatedError)
    try:
        api_id, api_hash, session, source_ref, target_ref, strict = config()
        # Validate serialization without printing the session or opening a connection.
        if StringSession(session).auth_key is None:
            raise ValueError('Missing session authorization key')
    except Exception as exc:
        log.critical('Configuration invalid: %s', type(exc).__name__)
        log.critical('Check Railway variables and generate a valid TELEGRAM_SESSION locally.')
        return

    dedup = Dedup()
    delay = 2
    while True:
        client = TelegramClient(
            StringSession(session), api_id, api_hash,
            auto_reconnect=True, connection_retries=5, retry_delay=1,
            sequential_updates=False, flood_sleep_threshold=60, catch_up=False,
        )
        try:
            log.info('Starting | source=%s | target=%s', source_ref, target_ref)
            # Never call start() or request an OTP on Railway.
            await client.connect()
            if await client.get_me() is None:
                log.critical('Session not authorized. Stop deployment and regenerate TELEGRAM_SESSION locally.')
                return
            source, target = await resolve_channels(client, source_ref, target_ref)
            forwarder = Forwarder(client, target, dedup, strict, auth_errors)
            client.add_event_handler(forwarder.handle, events.NewMessage(chats=[source]))
            log.info('READY | live updates | 5-minute dedup | strict_filter=%s', strict)
            delay = 2
            await client.run_until_disconnected()
            if forwarder.auth_failure:
                return
            log.warning('Disconnected; reconnecting.')
        except auth_errors as exc:
            log.critical('Session invalid (%s). Generate a new TELEGRAM_SESSION locally.', type(exc).__name__)
            return
        except (ValueError, errors.ChannelPrivateError, errors.UsernameInvalidError, errors.UsernameNotOccupiedError) as exc:
            log.critical('Channel/configuration error: %s', exc)
            return
        except errors.FloodWaitError as exc:
            delay = max(delay, exc.seconds)
            log.warning('Telegram rate limit; respecting wait of %s seconds.', exc.seconds)
        except Exception as exc:
            log.exception('Connection/update failure: %s', exc)
        finally:
            try:
                await client.disconnect()
            except Exception as exc:
                log.warning('Disconnect cleanup failed: %s', type(exc).__name__)
        await asyncio.sleep(delay)
        delay = min(delay * 2, 60)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format='%(asctime)s [%(levelname)s] %(message)s')
    # Suppress routine update-difference messages, keep warnings and errors.
    logging.getLogger('telethon').setLevel(logging.WARNING)
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
