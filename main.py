from aiohttp import web
import aiohttp
from database import db
import os

SECRET_KEY = os.getenv("RECAPTCHA_SECRET_KEY")
BOT_TOKEN = os.getenv("BOT_TOKEN")
TELEGRAM_API = f"https://api.telegram.org/bot{BOT_TOKEN}"

routes = web.RouteTableDef()


async def send_telegram_message(chat_id: int, text: str):
    reply_keyboard = {
        "keyboard": [["▶️ Tài khoản"], ["🎯 Xổ số hôm nay", "🎁Dự đoán XSMB"]],
        "resize_keyboard": True,
    }

    async with aiohttp.ClientSession() as session:
        await session.post(
            f"{TELEGRAM_API}/sendMessage",
            json={"chat_id": chat_id, "text": text, "reply_markup": reply_keyboard},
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
            uid, "✅ Xác thực thành công!\nBạn có thể quay lại bot và tiếp tục sử dụng."
        )

        return web.Response(
            text="Xác thực thành công! Quay lại Telegram.", content_type="text/html"
        )

    return web.Response(text="Xác thực thất bại, thử lại.")


async def init_app():
    await db.init()
    app = web.Application()
    app.add_routes(routes)
    return app


web.run_app(init_app(), port=int(os.getenv("PORT", 8080)))
