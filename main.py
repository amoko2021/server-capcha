from aiohttp import web
import aiohttp
import asyncio
from database import db
import os
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from zoneinfo import ZoneInfo
import logging

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)

# ================== CONFIG ==================
SECRET_KEY = os.getenv("RECAPTCHA_SECRET_KEY")
BOT_TOKEN = os.getenv("BOT_TOKEN")
CHANNEL_ID = int(os.getenv("CHANNEL_ID"))
RESULT_URL = os.getenv("RESULT_URL_V2")

TELEGRAM_API = f"https://api.telegram.org/bot{BOT_TOKEN}"
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
REWARD_AMOUNT = int(os.getenv("REWARD_AMOUNT", "25000"))  # Tiền thưởng trúng số đặc biệt
LOTO_REWARD_PER_HIT = int(os.getenv("LOTO_REWARD_PER_HIT", "5000"))  # Tiền thưởng mỗi lần trúng lô

SEND_SEM = asyncio.Semaphore(25)  # rate-limit Telegram
routes = web.RouteTableDef()
# ============================================


# ================== UTILS ==================
async def get_results_json(session: aiohttp.ClientSession):
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(RESULT_URL, timeout=10) as resp:
                if resp.status != 200:
                    return {}, ""
                data = await resp.json()
                return data.get("results", {}), data.get("time", "")
    except Exception:
        return {}, ""


async def send_telegram_message(
    session: aiohttp.ClientSession,
    chat_id: int,
    text: str,
    with_keyboard: bool = False,
):
    async with SEND_SEM:
        try:
            payload = {
                "chat_id": chat_id,
                "text": text,
                "parse_mode": "HTML",
            }

            if with_keyboard:
                payload["reply_markup"] = {
                    "keyboard": [["Tài khoản"], ["🎯 Xổ số hôm nay", "🎁Dự đoán XSMB"], ["Mời bạn bè nhận thưởng"]],
                    "resize_keyboard": True,
                }

            async with session.post(
                f"{TELEGRAM_API}/sendMessage",
                json=payload,
                timeout=10,
            ):
                pass

        except Exception as e:
            print(f"[SEND FAIL] {chat_id}: {e}")

        await asyncio.sleep(0.04)  # chống 429


# ================== CRON JOB ==================
async def check_xsmb_result_job():
    messages = []

    async with aiohttp.ClientSession() as session:
        async with db.pool.acquire() as conn:
            async with conn.transaction():

                # 1️⃣ tránh chạy 2 lần / ngày
                exists = await conn.fetchval(
                    """
                    SELECT 1
                    FROM xsmb_result
                    WHERE result_date =
                          (NOW() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date
                    """
                )
                if exists:
                    print("[XSMB] Already processed today")
                    return

                # 2️⃣ lấy kết quả
                result, date = await get_results_json(session)
                if not result or "ĐB" not in result:
                    print("[XSMB] Result not ready")
                    return

                win_number = result["ĐB"][0][-2:]

                # 2.1️⃣ Xử lý LÔ (LOTO) - đếm số lần xuất hiện của các số 2 chữ số
                loto_count = {}  # {số_2_chữ_số: số_lần_xuất_hiện}
                for prize_key in ["ĐB", "G1", "G2", "G3", "G4", "G5", "G6", "G7"]:
                    for number in result.get(prize_key, []):
                        last_two = number[-2:]
                        loto_count[last_two] = loto_count.get(last_two, 0) + 1

                # 3️⃣ thống kê MINIGAME
                total_players = await conn.fetchval(
                    """
                    SELECT COUNT(*)
                    FROM minigame
                    WHERE (time_guess AT TIME ZONE 'Asia/Ho_Chi_Minh')::date =
                          (NOW() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date
                      AND guess_number IS NOT NULL
                    """
                )

                winners = await conn.fetch(
                    """
                    SELECT user_id
                    FROM minigame
                    WHERE (time_guess AT TIME ZONE 'Asia/Ho_Chi_Minh')::date =
                          (NOW() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date
                      AND guess_number = $1
                    """,
                    win_number,
                )

                losers = await conn.fetch(
                    """
                    SELECT user_id
                    FROM minigame
                    WHERE (time_guess AT TIME ZONE 'Asia/Ho_Chi_Minh')::date =
                          (NOW() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date
                      AND guess_number IS NOT NULL
                      AND guess_number != $1
                    """,
                    win_number,
                )

                # 4️⃣ cộng tiền MINIGAME + gom message
                for row in winners:
                    await conn.execute(
                        """
                        UPDATE users
                        SET balance = balance + $1
                        WHERE user_id = $2
                        """,
                        REWARD_AMOUNT,
                        row["user_id"],
                    )

                    messages.append(
                        (
                            row["user_id"],
                            f"🎉 <b>CHÚC MỪNG BẠN!</b>\n\n"
                            f"🎯 Số trúng: <b>{win_number}</b>\n"
                            f"💰 Nhận được <b>{REWARD_AMOUNT:,} VNĐ</b>",
                            False,
                        )
                    )

                for row in losers:
                    messages.append(
                        (
                            row["user_id"],
                            f"😢 <b>Rất tiếc!</b>\n\n"
                            f"🎯 Số trúng hôm nay: <b>{win_number}</b>\n"
                            f"👉 Hẹn may mắn ngày mai!",
                            False,
                        )
                    )

                # 4.1️⃣ Xử lý LOTO - thống kê và trả thưởng
                total_loto_players = await conn.fetchval(
                    """
                    SELECT COUNT(*)
                    FROM minigame
                    WHERE (time_guess AT TIME ZONE 'Asia/Ho_Chi_Minh')::date =
                          (NOW() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date
                      AND guess_number_loto IS NOT NULL
                    """
                )

                loto_players = await conn.fetch(
                    """
                    SELECT user_id, guess_number_loto
                    FROM minigame
                    WHERE (time_guess AT TIME ZONE 'Asia/Ho_Chi_Minh')::date =
                          (NOW() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date
                      AND guess_number_loto IS NOT NULL
                    """
                )

                loto_winners_count = 0
                total_loto_payout = 0

                for row in loto_players:
                    user_loto = row["guess_number_loto"]
                    hits = loto_count.get(user_loto, 0)

                    if hits > 0:
                        # Trúng lô
                        reward = hits * LOTO_REWARD_PER_HIT
                        loto_winners_count += 1
                        total_loto_payout += reward

                        await conn.execute(
                            """
                            UPDATE users
                            SET balance = balance + $1
                            WHERE user_id = $2
                            """,
                            reward,
                            row["user_id"],
                        )

                        messages.append(
                            (
                                row["user_id"],
                                f"🎊 <b>TRÚNG LÔ!</b>\n\n"
                                f"🎯 Số lô của bạn: <b>{user_loto}</b>\n"
                                f"✨ Về <b>{hits} nháy</b>\n"
                                f"💰 Nhận được <b>{reward:,} VNĐ</b>",
                                False,
                            )
                        )
                    else:
                        # Không trúng
                        messages.append(
                            (
                                row["user_id"],
                                f"😢 <b>Lô không trúng!</b>\n\n"
                                f"🎯 Số lô của bạn: <b>{user_loto}</b>\n"
                                f"👉 Chúc may mắn lần sau!",
                                False,
                            )
                        )

                # 5️⃣ gửi channel (bao gồm cả thống kê LOTO)
                channel_message = (
                    f"📢 <b>KẾT QUẢ MINIGAME XSMB ngày {date}</b>\n\n"
                    f"🎯 <b>Số đặc biệt:</b> {win_number}\n"
                    f"👥 <b>Tham gia:</b> {total_players}\n"
                    f"🏆 <b>Trúng:</b> {len(winners)}\n"
                    f"💰 <b>Thưởng:</b> {REWARD_AMOUNT:,} VNĐ\n\n"
                    f"🎲 <b>LOTO (LÔ):</b>\n"
                    f"👥 <b>Tham gia:</b> {total_loto_players}\n"
                    f"🏆 <b>Trúng:</b> {loto_winners_count}\n"
                    f"💵 <b>Tổng thưởng:</b> {total_loto_payout:,} VNĐ\n\n"
                    f"🔰 @ket_qua_xsmb_bot"
                )

                messages.append((CHANNEL_ID, channel_message, False))
                messages.append((-1001783558982, channel_message, False))

                # 6️⃣ đánh dấu đã xử lý
                await conn.execute(
                    """
                    INSERT INTO xsmb_result (result_date, win_number)
                    VALUES (
                        (NOW() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date,
                        $1
                    )
                    """,
                    win_number,
                )

        # 7️⃣ gửi Telegram song song sau khi commit DB
        await asyncio.gather(
            *[
                send_telegram_message(session, chat_id, text, kb)
                for chat_id, text, kb in messages
            ]
        )

    logging.info("[XSMB] Result processing completed")


# ================== CAPTCHA ==================
@routes.get("/verify")
async def verify_page(request):
    uid = request.query["uid"]
    token = request.query["token"]
    invite_id = request.query['invite_id']

    stored = await db.get_pending_token(int(uid))
    if stored != token:
        return web.Response(text="Token không hợp lệ!")

    with open("verify.html", "r", encoding="utf-8") as f:
        html = f.read().replace("{{uid}}", uid).replace("{{token}}", token)

    return web.Response(text=html, content_type="text/html")


@routes.post("/submit")
async def submit(request):
    data = await request.post()
    uid = int(data["uid"])
    token = data["token"]
    captcha = data.get("g-recaptcha-response")

    stored = await db.get_pending_token(uid)
    if stored != token:
        return web.Response(text="Token không hợp lệ!")

    async with aiohttp.ClientSession() as session:
        async with session.post(
            "https://www.google.com/recaptcha/api/siteverify",
            data={"secret": SECRET_KEY, "response": captcha},
        ) as resp:
            result = await resp.json()

    if result.get("success"):
        await db.set_verified(uid)
        invite = await db.get_invite(uid)

        if invite and not invite["rewarded"]:
            inviter_id = invite["inviter_user_id"]

            if inviter_id != uid:
                await db.add_balance(inviter_id, 1000)
                await db.mark_invite_rewarded(uid)
                async with aiohttp.ClientSession() as session:
                    await send_telegram_message(
                        session,
                        inviter_id,
                        f"🎉 Bạn vừa nhận được <b>1,000 VNĐ</b> từ việc mời bạn bè tham gia bot và xác thực thành công!",
                    )
                logging.info(f"Inviter {inviter_id} rewarded for inviting {uid}")

        async with aiohttp.ClientSession() as session:
            await send_telegram_message(
                session,
                uid,
                "✅ <b>Xác thực thành công!</b>\nBạn có thể quay lại bot.",
                with_keyboard=True,
            )
            logging.info(f"Sent verification success message to {uid}")
        logging.info(f"User {uid} verified successfully")

        return web.Response(text="Xác thực thành công!")

    return web.Response(text="Xác thực thất bại!")


# ================== APP ==================
async def init_app():
    await db.init()

    scheduler = AsyncIOScheduler(timezone=VN_TZ)
    scheduler.add_job(check_xsmb_result_job, trigger="cron", hour=18, minute=45)
    scheduler.start()

    app = web.Application()
    app.add_routes(routes)
    return app


web.run_app(init_app(), port=int(os.getenv("PORT", 8080)))
