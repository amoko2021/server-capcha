from aiohttp import web
import aiohttp
import asyncio
from database import db
import os
import logging

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)

# ================== CONFIG ==================
SECRET_KEY = os.getenv("RECAPTCHA_SECRET_KEY")
BOT_TOKEN = os.getenv("BOT_TOKEN")
CHANNEL_ID = int(os.getenv("CHANNEL_ID"))
SUB_CHANNEL_ID = int(os.getenv("SUB_CHANNEL_ID", "-1001783558982"))
RESULT_URL = os.getenv("RESULT_URL_V2")
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "admin123")  # Change this in production!

TELEGRAM_API = f"https://api.telegram.org/bot{BOT_TOKEN}"
REWARD_AMOUNT = int(
    os.getenv("REWARD_AMOUNT", "25000")
)  # Tiền thưởng trúng số đặc biệt
LOTO_REWARD_PER_HIT = int(
    os.getenv("LOTO_REWARD_PER_HIT", "5000")
)  # Tiền thưởng mỗi lần trúng lô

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
    with_inline_webapp: bool = False,
    with_inline_buttons: bool = False,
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
                    "keyboard": [
                        ["Tài khoản"],
                        ["🎯 Xổ số hôm nay", "🎁Dự đoán XSMB"],
                        ["Mời bạn bè nhận thưởng"],
                    ],
                    "resize_keyboard": True,
                }
            if with_inline_webapp:
                payload["reply_markup"] = {
                    "inline_keyboard": [
                        [
                            {
                                "text": "Tham gia",
                                "web_app": {
                                    "url": "https://tele-web-app-production-81db.up.railway.app"
                                },
                            }
                        ]
                    ]
                }
            if with_inline_buttons:
                payload["reply_markup"] = {
                    "inline_keyboard": [
                        [
                            {
                                "text": "Xem kết quả",
                                "url": "https://t.me/ket_qua_xsmb_bot/xsmb",
                            }
                        ]
                    ]
                }

            async with session.post(
                f"{TELEGRAM_API}/sendMessage",
                json=payload,
                timeout=10,
            ) as resp:
                response_data = await resp.json()
                logging.info(
                    f"[SEND RESPONSE] {chat_id}: status={resp.status}, data={response_data}"
                )

        except Exception as e:
            logging.error(f"[SEND FAIL] {chat_id}: {e}")

        await asyncio.sleep(0.04)  # chống 429


# ================== CAPTCHA ==================
@routes.get("/admin")
async def admin_page(request):
    """Serve the admin panel page"""
    token = request.query.get("token", "")

    if not token or token != ADMIN_TOKEN:
        return web.Response(text="Unauthorized", status=401)

    with open("admin.html", "r", encoding="utf-8") as f:
        html = f.read().replace("{{token}}", token)

    return web.Response(text=html, content_type="text/html")


@routes.post("/admin/process-withdraws")
async def admin_process_withdraws(request):
    """Process pending withdraw requests: mark as 'approved' and set updated_at.

    This endpoint does NOT perform actual payment transfers — it marks requests
    as processed and notifies users via Telegram. Requires `X-Admin-Token`.
    """
    token = request.headers.get("X-Admin-Token", "")
    if not token or token != ADMIN_TOKEN:
        return web.json_response({"error": "Unauthorized"}, status=401)

    async with db.pool.acquire() as conn:
        pending = await conn.fetch(
            "SELECT id, user_id, amount, status, created_at FROM withdraw_requests WHERE status = 'pending' ORDER BY created_at"
        )

        processed = []
        async with conn.transaction():
            for row in pending:
                wid = row["id"]
                user_id = row["user_id"]
                amount = float(row["amount"])

                # Mark as approved
                await conn.execute(
                    "UPDATE withdraw_requests SET status = 'approved' WHERE id = $1",
                    wid,
                )

                # Optional: deduct balance or perform other checks here
                # Notify user via Telegram (best-effort)
                try:
                    async with aiohttp.ClientSession() as session:
                        await send_telegram_message(
                            session,
                            user_id,
                            f"💸 Yêu cầu rút tiền của bạn (# {wid}) đã được duyệt: {amount:,} VNĐ. Chúng tôi sẽ xử lý giao dịch sớm.",
                        )
                except Exception:
                    pass

                processed.append(
                    {
                        "id": wid,
                        "user_id": user_id,
                        "amount": amount,
                    }
                )

    return web.json_response(
        {
            "processed_count": len(processed),
            "processed": processed,
        }
    )


@routes.get("/verify")
async def verify_page(request):
    uid = request.query["uid"]
    token = request.query["token"]
    invite_id = request.query["invite_id"]

    stored = await db.get_pending_token(int(uid))
    if stored != token:
        return web.Response(text="Token không hợp lệ!")

    with open("verify.html", "r", encoding="utf-8") as f:
        html = f.read().replace("{{uid}}", uid).replace("{{token}}", token)

    return web.Response(text=html, content_type="text/html")


@routes.get("/admin/withdraws/pending")
async def get_pending_withdraws(request):
    try:
        token = request.headers.get("X-Admin-Token", "")
        if token != ADMIN_TOKEN:
            return web.json_response({"error": "Unauthorized"}, status=401)

        async with db.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT id, user_id, amount, created_at, bank_info
                FROM withdraw_requests
                WHERE status = 'pending'
                ORDER BY created_at
                """
            )

        items = []
        for r in rows:
            items.append(
                {
                    "id": r["id"],
                    "user_id": r["user_id"],
                    "amount": float(r["amount"]),
                    "created_at": r["created_at"].isoformat(),
                    "bank_info": r["bank_info"] or "N/A",
                }
            )

        return web.json_response({"items": items})

    except Exception as e:
        import traceback

        traceback.print_exc()
        return web.json_response({"error": str(e)}, status=500)


@routes.post("/admin/withdraws/{id}/approved")
async def approve_withdraw(request):
    try:
        token = request.headers.get("X-Admin-Token", "")
        if token != ADMIN_TOKEN:
            return web.json_response({"error": "Unauthorized"}, status=401)

        wid = int(request.match_info["id"])

        async with db.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT user_id, amount, bank_info FROM withdraw_requests WHERE id = $1 AND status = 'pending'",
                wid,
            )
            if not row:
                return web.json_response({"error": "Withdrawal not found or not pending"}, status=404)

            user_id = row['user_id']
            amount = row['amount']
            bank_info = row['bank_info']

            # Parse and mask bank info
            if bank_info:
                parts = bank_info.split(" - ")
                if len(parts) == 3:
                    name, number, bank_name = parts
                    masked_number = number[:2] + "****" + number[-2:]
                    formatted_bank_info = (
                        f"<b>👤 Tên:</b> {name}\n"
                        f"<b>💳 Số tài khoản:</b> {masked_number}\n"
                        f"<b>🏦 Ngân hàng:</b> {bank_name}"
                    )
                else:
                    formatted_bank_info = bank_info
            else:
                formatted_bank_info = "N/A"

            await conn.execute(
                """
                UPDATE withdraw_requests
                SET status = 'paid'
                WHERE id = $1 AND status = 'pending'
            """,
                wid,
            )

        async with aiohttp.ClientSession() as session:
            await send_telegram_message(
                session,
                SUB_CHANNEL_ID,
                f"<b>✅ Chuyển khoản thành công!</b>\n\n" +
                f"<b>💰 Số tiền:</b> {amount:,} VNĐ\n" +
                f"{formatted_bank_info}\n\n",
                with_inline_buttons=True
            )

        return web.json_response({"ok": True})
    except Exception as e:
        import traceback

        traceback.print_exc()
        return web.json_response({"error": str(e)}, status=500)


@routes.post("/admin/withdraws/{id}/canceled")
async def cancel_withdraw(request):
    try:
        token = request.headers.get("X-Admin-Token", "")
        if token != ADMIN_TOKEN:
            return web.json_response({"error": "Unauthorized"}, status=401)

        wid = int(request.match_info["id"])

        async with db.pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE withdraw_requests
                SET status = 'canceled'
                WHERE id = $1 AND status = 'pending'
            """,
                wid,
            )

        return web.json_response({"ok": True})
    except Exception as e:
        import traceback

        traceback.print_exc()
        return web.json_response({"error": str(e)}, status=500)


@routes.get("/logs")
async def serve_logs_page(request):
    """Serve the logs viewer HTML page"""
    with open("logs.html", "r", encoding="utf-8") as f:
        html = f.read()
    return web.Response(text=html, content_type="text/html")


@routes.get("/api/logs")
async def get_logs(request):
    """API endpoint to get logs with filtering and pagination"""
    try:
        # Get query parameters
        level = request.query.get("level")
        limit = int(request.query.get("limit", 100))
        offset = int(request.query.get("offset", 0))
        search = request.query.get("search")

        # Validate limit
        if limit > 1000:
            limit = 1000

        # Get logs from database
        result = await db.get_logs(level=level, limit=limit, offset=offset, search=search)

        # Convert datetime objects to ISO format strings
        for log in result['logs']:
            if log.get('created_at'):
                log['created_at'] = log['created_at'].isoformat()

        return web.json_response(result)

    except Exception as e:
        logging.error(f"Error fetching logs: {e}")
        return web.json_response(
            {"error": str(e)},
            status=500
        )


@routes.post("/api/logs/clear")
async def clear_logs(request):
    """API endpoint to clear old logs"""
    try:
        days = 7  # Delete logs older than 7 days
        deleted = await db.clear_old_logs(days=days)

        return web.json_response({
            "success": True,
            "deleted": deleted,
            "message": f"Deleted {deleted} logs older than {days} days"
        })

    except Exception as e:
        logging.error(f"Error clearing logs: {e}")
        return web.json_response(
            {"error": str(e)},
            status=500
        )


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
        # invite = await db.get_invite(uid)

        # if invite and not invite["rewarded"]:
        #     inviter_id = invite["inviter_user_id"]

        #     if inviter_id != uid:
        #         await db.add_balance(inviter_id, 1000)
        #         await db.mark_invite_rewarded(uid)
        #         async with aiohttp.ClientSession() as session:
        #             await send_telegram_message(
        #                 session,
        #                 inviter_id,
        #                 f"🎉 Bạn vừa nhận được <b>1,000 VNĐ</b> từ việc mời bạn bè tham gia bot và xác thực thành công!",
        #             )
        #         logging.info(f"Inviter {inviter_id} rewarded for inviting {uid}")

        async with aiohttp.ClientSession() as session:
            await send_telegram_message(
                session,
                uid,
                "✅ <b>Xác thực thành công!</b>\nBạn có thể quay lại bot.",
                with_inline_webapp=True,
            )
            logging.info(f"Sent verification success message to {uid}")
        logging.info(f"User {uid} verified successfully")

        with open("success.html", "r", encoding="utf-8") as f:
            html = f.read()
        return web.Response(text=html, content_type='text/html')

    return web.Response(text="Xác thực thất bại!")


# ================== APP ==================
async def init_app():
    await db.init()

    app = web.Application()
    app.add_routes(routes)
    return app


web.run_app(init_app(), port=int(os.getenv("PORT", 8080)))
