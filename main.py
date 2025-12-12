from aiohttp import web
import aiohttp
from database import Database
import os

db = Database()
SECRET_KEY = os.getenv("RECAPTCHA_SECRET_KEY")

routes = web.RouteTableDef()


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

    # kiểm tra token pending
    stored = await db.get_pending_token(uid)
    if stored != user_token:
        return web.Response(text="Token không hợp lệ!")

    # gọi Google API
    async with aiohttp.ClientSession() as session:
        resp = await session.post(
            "https://www.google.com/recaptcha/api/siteverify",
            data={
                "secret": SECRET_KEY,
                "response": captcha_resp
            }
        )
        result = await resp.json()

    if result.get("success"):
        await db.set_verified(uid)
        return web.Response(text="Xác thực thành công! Quay lại Telegram.")
    else:
        return web.Response(text="Xác thực thất bại, thử lại.")


async def init_app():
    await db.connect()
    app = web.Application()
    app.add_routes(routes)
    return app


web.run_app(init_app(), port=os.getenv("PORT", 8080))
