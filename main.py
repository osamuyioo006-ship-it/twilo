import asyncio
import re
import time
import requests
from datetime import datetime, timedelta
from telethon import TelegramClient, events, Button

API_ID = 37972535
API_HASH = "e036f1ff4ec12b12b00ea8966827a74b"
SESSION = "newsession"
BOT_USERNAME = "@Naijasmsonlinebot"   # bot that sends the verification code message
BOT_TOKEN = "8360348188:AAFE5QV4t6qsSjYQg6hw_6jxvDpPyiPa5Os"#ather token for the control bot
LOOPS = 6
GROUP_ID = -1005931395023

client = TelegramClient(SESSION, API_ID, API_HASH)              # your account
bot = TelegramClient("control_bot_session", API_ID, API_HASH)   # control bot


class C:
    GREEN = "\033[92m"
    YELLOW = "\033[93m"
    RED = "\033[91m"
    CYAN = "\033[96m"
    BOLD = "\033[1m"
    END = "\033[0m"


def log(msg, color=C.CYAN):
    print(f"{color}{msg}{C.END}")


NAV_KEYBOARD = [
    [Button.text("Start", resize=True), Button.text("Quequ", resize=True)],
    [Button.text("End", resize=True)],
]

FROM_NUMBERS = {"1": "+17372508034", "2": "+17372212163"}

SMS_BODIES = [
    "sms_appointment_reminders", "sms_order_confirmation", "sms_event_notifications",
    "sms_marketing_promotions", "sms_customer_support", "sms_delivery_updates",
    "sms_2fa", "sms_internal_alerts",
]
FINAL_STATUSES = {"delivered", "failed", "undelivered"}

twilio_cfg = None
code_futures = {}
chat_state = {}
STATE_AWAIT_CURL = "await_curl"
STATE_READY = "ready"

history = {}
panel_start_time = None

active_sms = {}              # number -> {"chat_id":, "task":}
verify_queue = asyncio.Queue()
verify_pending = []
verify_current_number = None
verify_current_task = None
verify_cancelled = set()


def anything_running():
    return bool(active_sms) or bool(verify_pending)


async def send_status(chat_id, text):
    # plain message, no per-message buttons — the nav keyboard at the
    # bottom of the chat (sent once) handles Start/Quequ/End
    await bot.send_message(chat_id, text)


async def maybe_prompt_for_number(chat_id):
    if not anything_running():
        chat_state[chat_id] = STATE_READY
        await bot.send_message(chat_id, "Nothing running. Send a number to test.")


def parse_twilio(text):
    svc = re.search(r"Services/(VA\w+)", text)
    auth = re.search(r"-u\s+[\"']?(AC\w+):(\w+)", text)
    if not svc or not auth:
        return None
    return {"service_sid": svc.group(1), "account_sid": auth.group(1), "auth_token": auth.group(2)}


def digits(s):
    return re.sub(r"\D", "", s)


def record_success(n=1):
    day = datetime.now().strftime("%A")
    history[day] = history.get(day, 0) + n


# ---------------- Verify flow ----------------

def send_verification(number):
    base = f"https://verify.twilio.com/v2/Services/{twilio_cfg['service_sid']}"
    r = requests.post(f"{base}/Verifications", data={"To": number, "Channel": "sms"},
                      auth=(twilio_cfg["account_sid"], twilio_cfg["auth_token"]), timeout=15)
    if r.ok:
        return True, None, None
    j = r.json()
    return False, j.get("code"), j.get("message")


def check_code(number, code):
    base = f"https://verify.twilio.com/v2/Services/{twilio_cfg['service_sid']}"
    r = requests.post(f"{base}/VerificationCheck", data={"To": number, "Code": code},
                      auth=(twilio_cfg["account_sid"], twilio_cfg["auth_token"]), timeout=15)
    if r.ok:
        return True, None, None
    j = r.json()
    return False, j.get("code"), j.get("message")


# @client.on(events.NewMessage(from_users=BOT_USERNAME))
# async def handler(event):
#     text = event.raw_text
#     phone = re.search(r"📞\s*`?(\+?\d+)`?", text)
#     service = re.search(r"Service:\s*`?(\w+)`?", text)
#     if not phone or not service or service.group(1).lower() != "twverify":
#         return
#     fut = code_futures.get(digits(phone.group(1)))
#     if not fut or fut.done():
#         return
#     markup = event.message.reply_markup
#     if not markup:
#         return
#     for row in markup.rows:
#         for b in row.buttons:
#             copy_text = getattr(b, "copy_text", None)
#             if copy_text:
#                 fut.set_result(copy_text)
#                 return

@client.on(events.NewMessage(chats=GROUP_ID))
async def handler(event):
    text = event.raw_text
    phone = re.search(r"📞\s*`?(\+?\d+)`?", text)
    service = re.search(r"Service:\s*`?(\w+)`?", text)
    if not phone or not service or service.group(1).lower() != "twverify":
        return
    fut = code_futures.get(digits(phone.group(1)))
    if not fut or fut.done():
        return
    markup = event.message.reply_markup
    if not markup:
        return
    for row in markup.rows:
        for b in row.buttons:
            copy_text = getattr(b, "copy_text", None)
            if copy_text:
                fut.set_result(copy_text)
                return

async def run_verify_test(chat_id, number):
    key = digits(number)
    fail_count = 0
    try:
        for i in range(1, LOOPS + 1):
            fut = asyncio.get_running_loop().create_future()
            code_futures[key] = fut
            log(f"[verify][{number}] post{i} - sending...", C.YELLOW)
            ok, err_code, err_msg = await asyncio.to_thread(send_verification, number)
            if not ok:
                fail_count += 1
                log(f"[verify][{number}] post{i} - send failed [{err_code}] {err_msg}", C.RED)
                await send_status(chat_id, f"[verify][{number}] post{i} - send failed\nError {err_code}: {err_msg}")
                if fail_count >= 2:
                    await send_status(chat_id, f"[verify][{number}] stopped after {fail_count} failures. Last error {err_code}: {err_msg}")
                    return
                continue
            try:
                code = await asyncio.wait_for(fut, timeout=60)
            except asyncio.TimeoutError:
                fail_count += 1
                log(f"[verify][{number}] post{i} - no code received", C.RED)
                await send_status(chat_id, f"[verify][{number}] post{i} - no code")
                if fail_count >= 2:
                    await send_status(chat_id, f"[verify][{number}] stopped after {fail_count} failures (no code).")
                    return
                continue
            ok, err_code, err_msg = await asyncio.to_thread(check_code, number, code)
            if not ok:
                fail_count += 1
                log(f"[verify][{number}] post{i} - check failed [{err_code}] {err_msg}", C.RED)
                await send_status(chat_id, f"[verify][{number}] post{i} - check failed\nError {err_code}: {err_msg}")
                if fail_count >= 2:
                    await send_status(chat_id, f"[verify][{number}] stopped after {fail_count} failures. Last error {err_code}: {err_msg}")
                    return
                continue
            log(f"[verify][{number}] post{i} - done ({code})", C.GREEN)
            await send_status(chat_id, f"[verify][{number}] post{i} - done {code}")
            record_success()
        log(f"[verify][{number}] all run complete", C.BOLD + C.GREEN)
        await send_status(chat_id, f"[verify][{number}] all run complete")
    except asyncio.CancelledError:
        log(f"[verify][{number}] ended by user", C.RED + C.BOLD)
        await bot.send_message(chat_id, f"[verify][{number}] ended.")
        raise
    finally:
        code_futures.pop(key, None)


async def verify_worker():
    global verify_current_number, verify_current_task
    while True:
        chat_id, number = await verify_queue.get()
        if number in verify_cancelled:
            verify_cancelled.discard(number)
            if number in verify_pending:
                verify_pending.remove(number)
            verify_queue.task_done()
            await maybe_prompt_for_number(chat_id)
            continue

        verify_current_number = number
        await send_status(chat_id, f"[verify] starting on {number}")
        task = asyncio.ensure_future(run_verify_test(chat_id, number))
        verify_current_task = task
        try:
            await task
        except asyncio.CancelledError:
            pass
        finally:
            verify_current_number = None
            verify_current_task = None
            if number in verify_pending:
                verify_pending.remove(number)
            verify_queue.task_done()
            await maybe_prompt_for_number(chat_id)


# ---------------- Bulk SMS flow ----------------

def send_sms(number, body, from_number):
    send_url = f"https://api.twilio.com/2010-04-01/Accounts/{twilio_cfg['account_sid']}/Messages.json"
    try:
        r = requests.post(send_url, auth=(twilio_cfg["account_sid"], twilio_cfg["auth_token"]),
                          data={"To": number, "From": from_number, "Body": body}, timeout=30)
        if not r.ok:
            return "failed", None, r.status_code
        data = r.json()
        return check_sms_status(data.get("sid")), data.get("sid"), None
    except requests.RequestException as e:
        return "failed", None, str(e)


def check_sms_status(message_sid):
    status_url = f"https://api.twilio.com/2010-04-01/Accounts/{twilio_cfg['account_sid']}/Messages/{message_sid}.json"
    last_status = "unknown"
    for _ in range(3):
        time.sleep(3)
        try:
            r = requests.get(status_url, auth=(twilio_cfg["account_sid"], twilio_cfg["auth_token"]), timeout=10)
            if r.ok:
                last_status = r.json().get("status", "unknown")
                if last_status in FINAL_STATUSES:
                    return last_status
        except requests.RequestException:
            pass
    return last_status


async def run_sms_test(chat_id, number, from_number):
    log(f"[sms][{number}] starting, from={from_number}", C.CYAN)
    await send_status(chat_id, f"[sms] starting on {number} (from {from_number})")
    consecutive_failures = 0
    sent_count = 0
    try:
        for i, body in enumerate(SMS_BODIES, 1):
            log(f"[sms][{number}] {i}/{len(SMS_BODIES)} sending '{body}'", C.YELLOW)
            status, sid, err = await asyncio.to_thread(send_sms, number, body, from_number)
            if status == "delivered":
                consecutive_failures = 0
                sent_count += 1
                log(f"[sms][{number}] {i}/{len(SMS_BODIES)} delivered (sid {sid})", C.GREEN)
                await send_status(chat_id, f"[sms][{number}] {i}/{len(SMS_BODIES)} delivered")
            else:
                consecutive_failures += 1
                log(f"[sms][{number}] {i}/{len(SMS_BODIES)} {status} err={err}", C.RED)
                await send_status(chat_id, f"[sms][{number}] {i}/{len(SMS_BODIES)} {status}")
                if consecutive_failures >= 2:
                    log(f"[sms][{number}] stopped, message not dropping, try another number", C.RED + C.BOLD)
                    await send_status(chat_id, f"[sms][{number}] stopped: message not dropping, try another number")
                    break
        if sent_count:
            record_success(sent_count)
        log(f"[sms][{number}] complete ({sent_count} delivered)", C.BOLD + C.GREEN)
        await send_status(chat_id, f"[sms][{number}] complete ({sent_count} delivered)")
    except asyncio.CancelledError:
        log(f"[sms][{number}] ended by user", C.RED + C.BOLD)
        await bot.send_message(chat_id, f"[sms][{number}] ended.")
        raise
    finally:
        active_sms.pop(number, None)
        await maybe_prompt_for_number(chat_id)


# ---------------- Bot commands ----------------

MENU = (
    "Commands:\n"
    "/run - start (send a number to test)\n"
    "/restart - clear config and start again\n"
    "/quequ - show numbers currently sms-running / verify-queued\n"
    "/mark - set a 1h50m timer, pings 'time's up' when done\n"
    "/history - weekly sms sent counts\n"
    "/timeleft - time left on the 2-day panel renewal countdown\n"
)


async def do_start(event):
    await event.respond(
        "Welcome to Twilio test script.\n\n" + MENU,
        buttons=NAV_KEYBOARD
    )
async def do_quequ(event):
    lines = []
    if active_sms:
        lines.append("SMS running: " + ", ".join(active_sms.keys()))
    if verify_pending:
        lines.append("Verify queue: " + ", ".join(verify_pending))
    if not lines:
        lines.append("Nothing running right now.")
    await event.respond("\n".join(lines))


async def do_end(event):
    all_numbers = list(dict.fromkeys(list(active_sms.keys()) + verify_pending))

    if not all_numbers:
        if twilio_cfg is not None:
            chat_state[event.chat_id] = STATE_READY
            await event.respond("Nothing running — reset.\nSend a number to test.")
        else:
            chat_state[event.chat_id] = STATE_AWAIT_CURL
            await event.respond("Nothing running — reset.\nPlease input your curl request.")
        return

    if len(all_numbers) == 1:
        await stop_number(event.chat_id, all_numbers[0])
        return

    await event.respond(
        "Multiple numbers running — reply with the number to end:\n" + "\n".join(all_numbers)
    )

async def stop_number(chat_id, number):
    stopped = False
    if number in active_sms:
        active_sms[number]["task"].cancel()
        stopped = True
    if verify_current_number == number and verify_current_task:
        verify_current_task.cancel()
        stopped = True
    elif number in verify_pending:
        verify_cancelled.add(number)
        stopped = True
    await bot.send_message(chat_id, f"Ending {number}..." if stopped else f"Nothing running for {number}.")


@bot.on(events.NewMessage(pattern="/start"))
async def start_handler(event):
    await do_start(event)


@bot.on(events.NewMessage(pattern="/restart"))
async def restart_handler(event):
    global twilio_cfg
    twilio_cfg = None
    chat_state[event.chat_id] = STATE_AWAIT_CURL
    await event.respond("Config cleared. Please input your new curl request.")


@bot.on(events.NewMessage(pattern="/run"))
async def run_handler(event):
    if twilio_cfg is None:
        chat_state[event.chat_id] = STATE_AWAIT_CURL
        await event.respond("Please input your curl request.")
    else:
        chat_state[event.chat_id] = STATE_READY
        await event.respond("Send a number to test.")


@bot.on(events.NewMessage(pattern="/quequ"))
async def quequ_handler(event):
    await do_quequ(event)


@bot.on(events.NewMessage(pattern="/mark"))
async def mark_handler(event):
    target = datetime.now() + timedelta(hours=1, minutes=50)
    await event.respond(f"Timer set for {target.strftime('%H:%M:%S')} (1h50m from now).")

    async def wait_and_ping(chat_id):
        await asyncio.sleep(1 * 3600 + 50 * 60)
        await bot.send_message(chat_id, "Time's up!")

    asyncio.create_task(wait_and_ping(event.chat_id))


@bot.on(events.NewMessage(pattern="/history"))
async def history_handler(event):
    if not history:
        await event.respond("No successful sends recorded yet.")
        return
    lines = [f"{day} - {count} sms sent" for day, count in history.items()]
    await event.respond("\n".join(lines))


@bot.on(events.NewMessage(pattern="/timeleft"))
async def timeleft_handler(event):
    if panel_start_time is None:
        await event.respond("Countdown hasn't started yet.")
        return
    remaining = timedelta(days=2) - (datetime.now() - panel_start_time)
    if remaining.total_seconds() <= 0:
        await event.respond("Time's up — go renew your panel.")
        return
    h, rem = divmod(int(remaining.total_seconds()), 3600)
    m, _ = divmod(rem, 60)
    await event.respond(f"Time left to renew panel: {h}h {m}m")


@bot.on(events.CallbackQuery(pattern=br"from:(1|2):(.+)"))
async def cb_from_number(event):
    choice = event.pattern_match.group(1).decode()
    number = event.pattern_match.group(2).decode()
    from_number = FROM_NUMBERS[choice]

    await event.edit(f"{number} — option {choice} ({from_number}) selected.")

    sms_task = asyncio.ensure_future(run_sms_test(event.chat_id, number, from_number))
    active_sms[number] = {"chat_id": event.chat_id, "task": sms_task}

    verify_pending.append(number)
    await verify_queue.put((event.chat_id, number))

    await send_status(event.chat_id, f"{number}: sms running now, verify queued (position {len(verify_pending)}).")
    await event.answer()


@bot.on(events.NewMessage)
async def message_handler(event):
    global twilio_cfg
    if event.raw_text.startswith("/"):
        return

    text = event.raw_text.strip()

    # persistent nav keyboard taps arrive as plain text
    if text.lower() == "start":
        await do_start(event)
        return
    if text.lower() == "quequ":
        await do_quequ(event)
        return
    if text.lower() == "end":
        await do_end(event)
        return

    state = chat_state.get(event.chat_id)

    if state == STATE_AWAIT_CURL:
        cfg = parse_twilio(text)
        if not cfg:
            await event.respond("Couldn't find the service SID or AC:token in that curl, try again.")
            return
        twilio_cfg = cfg
        chat_state[event.chat_id] = STATE_READY
        log(f"[CONFIG] Service SID: {cfg['service_sid']} | Account SID: {cfg['account_sid']} | Auth token: {cfg['auth_token']}", C.GREEN)
        await event.respond(
            "Twilio credentials gotten:\n"
            f"  Service SID: {cfg['service_sid']}\n"
            f"  Account SID: {cfg['account_sid']}\n"
            f"  Auth token : {cfg['auth_token']}\n\n"
            "Send a number to test.",
            buttons=NAV_KEYBOARD
        )
        return

    if state == STATE_READY:
        # is this a number, or a reply picking which running number to end?
        if re.fullmatch(r"\+234\d{10}", text) and (text in active_sms or text in verify_pending):
            await stop_number(event.chat_id, text)
            return

        if not re.fullmatch(r"\+234\d{10}", text):
            await event.respond("Not a number, please retry. Must start with +234 and be 13 digits total.")
            return

        await event.respond(
            f"Which FROM number for {text}?",
            buttons=[[
                Button.inline(f"1) {FROM_NUMBERS['1']}", f"from:1:{text}".encode()),
                Button.inline(f"2) {FROM_NUMBERS['2']}", f"from:2:{text}".encode()),
            ]]
        )
        return

    await event.respond("Send /start first.")


async def main():
    global panel_start_time
    await client.start()
    await bot.start(bot_token=BOT_TOKEN)
    panel_start_time = datetime.now()
    log("Bot is running.", C.BOLD + C.GREEN)
    asyncio.create_task(verify_worker())
    await asyncio.gather(client.run_until_disconnected(), bot.run_until_disconnected())


asyncio.run(main())
