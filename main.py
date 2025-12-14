from aiohttp import web
import aiohttp
from database import db
import os
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from zoneinfo import ZoneInfo
from datetime import datetime
import requests

SECRET_KEY = os.getenv("RECAPTCHA_SECRET_KEY")
BOT_TOKEN = os.getenv("BOT_TOKEN")
CHANNEL_ID = int(os.getenv("CHANNEL_ID"))
TELEGRAM_API = f"https://api.telegram.org/bot{BOT_TOKEN}"

routes = web.RouteTableDef()

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
REWARD_AMOUNT = 10_000


async def get_results_json():
    results_url = os.getenv("RESULT_URL_V2")

    try:
        response = requests.get(results_url)

        if response.status_code == 200:
            data = response.json()
            return data["results"]
        else:
            return {}
    except Exception as e:
        return {}


async def check_xsmb_result_job():
    async with db.pool.acquire() as conn:
        async with conn.transaction():
            # 1️⃣ tránh chạy 2 lần / ngày
            exists = await conn.fetchrow(
                """
                SELECT 1 FROM xsmb_result
                WHERE result_date =
                      (NOW() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date
                """
            )
            if exists:
                return

            # 2️⃣ lấy kết quả
            result = await get_results_json()
            special_prize = result["ĐB"][0]
            win_number = special_prize[-2:]

            # 👉 Đếm số người tham gia
            total_players = await conn.fetchval(
                """
                SELECT COUNT(*)
                FROM minigame
                WHERE (time_guess AT TIME ZONE 'Asia/Ho_Chi_Minh')::date =
                      (NOW() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date
                """
            )

            # 3️⃣ người trúng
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

            winner_count = len(winners)

            # 4️⃣ cộng tiền + gửi tin cho người trúng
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

                await send_telegram_message(
                    row["user_id"],
                    f"🎉 CHÚC MỪNG BẠN!\n\n"
                    f"🎯 Số trúng: {win_number}\n"
                    f"💰 Bạn nhận được {REWARD_AMOUNT:,} VNĐ",
                )

            # 5️⃣ gửi cho người không trúng
            losers = await conn.fetch(
                """
                SELECT user_id
                FROM minigame
                WHERE (time_guess AT TIME ZONE 'Asia/Ho_Chi_Minh')::date =
                      (NOW() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date
                  AND guess_number != $1
                """,
                win_number,
            )

            for row in losers:
                await send_telegram_message(
                    row["user_id"],
                    f"😢 Rất tiếc!\n\n"
                    f"🎯 Số trúng hôm nay: {win_number}\n"
                    f"👉 Chúc bạn may mắn vào ngày mai!",
                )

            # 6️⃣ gửi thông báo lên CHANNEL
            await send_telegram_message(
                CHANNEL_ID,
                f"📢 <b>KẾT QUẢ MINIGAME XSMB HÔM NAY</b>\n\n"
                f"🎯 <b>Số trúng:</b> {win_number}\n"
                f"👥 <b>Số người tham gia:</b> {total_players}\n"
                f"🏆 <b>Số người trúng:</b> {winner_count}\n"
                f"💰 <b>Thưởng mỗi người:</b> {REWARD_AMOUNT:,} VNĐ"
                f"🔰 Tham gia minigame hàng ngày tại bot @ket_qua_xsmb_bot để có cơ hội trúng thưởng!",
                with_keyboard=False,
            )

            # 7️⃣ đánh dấu đã xử lý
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


async def send_telegram_message(chat_id: int, text: str, with_keyboard: bool = False):
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
    }

    if with_keyboard:
        payload["reply_markup"] = {
            "keyboard": [["Tài khoản"], ["🎯 Xổ số hôm nay", "🎁Dự đoán XSMB"]],
            "resize_keyboard": True,
        }

    async with aiohttp.ClientSession() as session:
        await session.post(
            f"{TELEGRAM_API}/sendMessage",
            json=payload,
        )


@routes.get("/verify")
async def verify_page(request):
    uid = request.query["uid"]
    token = request.query["token"]

    stored_token = await db.get_pending_token(int(uid))
    if stored_token != token:
        return web.Response(text="Token không hợp lệ!")

    # render HTML
    with open("verify.html", "r") as f:
        html = f.read().replace("{{uid}}", uid).replace("{{token}}", token)

    return web.Response(text=html, content_type="text/html")


@routes.post("/submit")
async def submit(request):
    data = await request.post()
    uid = int(data["uid"])
    user_token = data["token"]
    captcha_resp = data.get("g-recaptcha-response")

    stored = await db.get_pending_token(uid)
    if stored != user_token:
        return web.Response(text="Token không hợp lệ!")

    async with aiohttp.ClientSession() as session:
        resp = await session.post(
            "https://www.google.com/recaptcha/api/siteverify",
            data={"secret": SECRET_KEY, "response": captcha_resp},
        )
        result = await resp.json()

    if result.get("success"):
        await db.set_verified(uid)

        await send_telegram_message(
            uid,
            "✅ Xác thực thành công!\nBạn có thể quay lại bot và tiếp tục sử dụng.",
            with_keyboard=True,
        )

        return web.Response(
            text="Xác thực thành công! Quay lại Telegram.", content_type="text/html"
        )

    return web.Response(text="Xác thực thất bại, thử lại.")


async def init_app():
    await db.init()

    scheduler = AsyncIOScheduler(timezone=VN_TZ)
    scheduler.add_job(check_xsmb_result_job, trigger="cron", hour=18, minute=45)
    scheduler.start()

    app = web.Application()
    app.add_routes(routes)
    return app


web.run_app(init_app(), port=int(os.getenv("PORT", 8080)))
