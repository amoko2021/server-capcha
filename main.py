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
SUB_CHANNEL_ID = int(os.getenv("SUB_CHANNEL_ID", "-1001783558982"))
RESULT_URL = os.getenv("RESULT_URL_V2")
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "admin123")  # Change this in production!

TELEGRAM_API = f"https://api.telegram.org/bot{BOT_TOKEN}"
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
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


# ================== CRON JOB ==================
async def check_xsmb_result_job(target_date=None):
    """
    Check XSMB result and distribute rewards.

    Args:
        target_date: Optional date string in format 'YYYY-MM-DD'.
                    If None, uses today's date in Vietnam timezone.
    """
    from datetime import datetime

    messages = []

    # Determine the target date
    if target_date:
        try:
            target_date_obj = datetime.strptime(target_date, "%Y-%m-%d").date()
        except ValueError:
            raise ValueError(f"Invalid date format: {target_date}. Use YYYY-MM-DD")
    else:
        target_date_obj = datetime.now(VN_TZ).date()

    async with aiohttp.ClientSession() as session:
        async with db.pool.acquire() as conn:
            async with conn.transaction():

                # 1️⃣ tránh chạy 2 lần / ngày
                exists = await conn.fetchval(
                    """
                    SELECT 1
                    FROM xsmb_result
                    WHERE result_date = $1
                    """,
                    target_date_obj,
                )
                if exists:
                    raise ValueError(
                        f"This date ({target_date_obj.strftime('%Y-%m-%d')}) has already been processed!"
                    )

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
                    WHERE (time_guess AT TIME ZONE 'Asia/Ho_Chi_Minh')::date = $1
                                          AND guess_number IS NOT NULL

                    """,
                    target_date_obj,
                )

                winners = await conn.fetch(
                    """
                    SELECT user_id, guess_number
                    FROM minigame
                    WHERE (time_guess AT TIME ZONE 'Asia/Ho_Chi_Minh')::date = $1
                      AND guess_number = $2
                    """,
                    target_date_obj,
                    win_number,
                )

                losers = await conn.fetch(
                    """
                    SELECT user_id, guess_number
                    FROM minigame
                    WHERE (time_guess AT TIME ZONE 'Asia/Ho_Chi_Minh')::date = $1
                      AND guess_number != $2
                    """,
                    target_date_obj,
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
                            f"🎯 Số bạn đoán: <b>{row['guess_number']}</b>\n"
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
                            f"🎯 Số bạn đoán: <b>{row['guess_number']}</b>\n"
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
                messages.append((SUB_CHANNEL_ID, channel_message, False))

                # 6️⃣ đánh dấu đã xử lý
                await conn.execute(
                    """
                    INSERT INTO xsmb_result (result_date, win_number)
                    VALUES ($1, $2)
                    """,
                    target_date_obj,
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


@routes.post("/admin/run-job")
async def admin_run_job(request):
    """Manually trigger the XSMB result checking job"""
    token = request.headers.get("X-Admin-Token", "")

    if not token or token != ADMIN_TOKEN:
        return web.json_response({"error": "Unauthorized"}, status=401)

    try:
        data = await request.json()
        target_date = data.get("date")

        logging.info(f"[ADMIN] Manual job triggered for date: {target_date}")
        await check_xsmb_result_job(target_date=target_date)
        return web.json_response({"message": "Job executed successfully!"}, status=200)
    except ValueError as e:
        error_msg = str(e)
        # Check if it's an "already processed" error or date format error
        if "already been processed" in error_msg:
            logging.warning(f"[ADMIN] {error_msg}")
            return web.json_response({"error": error_msg}, status=409)
        else:
            logging.error(f"[ADMIN] Invalid date format: {error_msg}")
            return web.json_response({"error": error_msg}, status=400)
    except Exception as e:
        logging.error(f"[ADMIN] Job execution failed: {e}")
        return web.json_response({"error": f"Job failed: {str(e)}"}, status=500)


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
            await conn.execute(
                """
                UPDATE withdraw_requests
                SET status = 'paid'
                WHERE id = $1 AND status = 'pending'
            """,
                wid,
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

    scheduler = AsyncIOScheduler(timezone=VN_TZ)
    scheduler.add_job(check_xsmb_result_job, trigger="cron", hour=18, minute=45)
    scheduler.start()

    app = web.Application()
    app.add_routes(routes)
    return app


web.run_app(init_app(), port=int(os.getenv("PORT", 8080)))
