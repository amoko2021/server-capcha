import asyncpg
import os


class Database:
    def __init__(self):
        url = os.getenv("DATABASE_URL")

        # Fix Railway: convert postgres:// → postgresql://
        if url.startswith("postgres://"):
            url = url.replace("postgres://", "postgresql://", 1)

        # Fix lỗi xuống dòng
        self.DATABASE_URL = url.strip()

        self.pool = None

    async def init(self):
        print("Database Connection")
        print("Attempting to connect to the database...")

        # 🔥 BẮT BUỘC CHO RAILWAY → SSL REQUIRE
        self.pool = await asyncpg.create_pool(
            dsn=self.DATABASE_URL,
            ssl="require",
            timeout=10,  # tránh treo vô tận
        )

        print("Connected to PostgreSQL!")
        await self.create_tables()

    async def create_tables(self):
        """Create tables if they don't exist"""
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS verify (
                    user_id BIGINT PRIMARY KEY,
                    verified BOOLEAN DEFAULT FALSE,
                    pending_token TEXT
                )
            """
            )
        print("Tables created successfully!")

    async def set_pending_token(self, user_id: int, token: str):
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE verify
                SET pending_token=$2
                WHERE user_id=$1
            """,
                user_id,
                token,
            )

    async def get_pending_token(self, user_id: int):
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT pending_token FROM verify WHERE user_id=$1
            """,
                user_id,
            )
            return row["pending_token"] if row else None

    async def set_verified(self, user_id: int):
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE verify
                SET verified=TRUE, pending_token=NULL
                WHERE user_id=$1
            """,
                user_id,
            )

    async def is_verified(self, user_id: int) -> bool:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT verified FROM verify WHERE user_id=$1
            """,
                user_id,
            )
            return row["verified"] if row else False

    async def is_result_checked_today(self) -> bool:
        row = await self.pool.fetchrow(
            """
            SELECT 1
            FROM xsmb_result
            WHERE result_date =
                (NOW() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date
            LIMIT 1
            """
        )
        return row is not None

    async def get_today_winners(self, win_number: str):
        return await self.pool.fetch(
            """
            SELECT user_id, guess_number
            FROM minigame
            WHERE (time_guess AT TIME ZONE 'Asia/Ho_Chi_Minh')::date =
                (NOW() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date
            AND guess_number = $1
            """,
            win_number,
        )

    async def get_today_losers(self, win_number: str):
        return await self.pool.fetch(
            """
            SELECT user_id
            FROM minigame
            WHERE (time_guess AT TIME ZONE 'Asia/Ho_Chi_Minh')::date =
                (NOW() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date
            AND guess_number != $1
            """,
            win_number,
        )

    async def insert_xsmb_result(self, win_number: str):
        await self.pool.execute(
            """
            INSERT INTO xsmb_result (result_date, win_number)
            VALUES (
                (NOW() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date,
                $1
            )
            ON CONFLICT (result_date) DO NOTHING
            """,
            win_number,
        )

    async def get_invite(self, uid):
        async with self.pool.acquire() as conn:
            return await conn.fetchrow("""
                SELECT * FROM invites WHERE invited_user_id=$1
            """, uid)

    async def mark_invite_rewarded(self, uid):
        async with self.pool.acquire() as conn:
            await conn.execute("""
                UPDATE invites SET rewarded=TRUE
                WHERE invited_user_id=$1
            """, uid)

    async def add_balance(self, user_id: int, amount: float) -> None:
            """Add balance to user account"""
            async with self.pool.acquire() as conn:
                await conn.execute(
                    """UPDATE users SET balance = balance + $1 WHERE user_id = $2""",
                    amount,
                    user_id,
                )            

    # ================== LOGS METHODS ==================
    async def get_logs(self, level=None, limit=100, offset=0, search=None):
        """Get logs with optional filtering"""
        async with self.pool.acquire() as conn:
            # Build query
            conditions = []
            params = []
            param_count = 1

            if level:
                conditions.append(f"level = ${param_count}")
                params.append(level)
                param_count += 1

            if search:
                conditions.append(f"message ILIKE ${param_count}")
                params.append(f"%{search}%")
                param_count += 1

            where_clause = "WHERE " + " AND ".join(conditions) if conditions else ""

            # Get total count
            total = await conn.fetchval(
                f"SELECT COUNT(*) FROM logs {where_clause}",
                *params
            )

            # Get logs
            logs = await conn.fetch(
                f"""
                SELECT * FROM logs
                {where_clause}
                ORDER BY created_at DESC, id DESC
                LIMIT ${param_count} OFFSET ${param_count + 1}
                """,
                *params,
                limit,
                offset
            )

            # Get stats
            stats = await conn.fetch(
                "SELECT level, COUNT(*) as count FROM logs GROUP BY level"
            )

            stats_dict = {row['level']: row['count'] for row in stats}
            stats_dict['total'] = total

            return {
                'logs': [dict(row) for row in logs],
                'total': total,
                'stats': stats_dict
            }

    async def clear_old_logs(self, days=7):
        """Delete logs older than specified days"""
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                """
                DELETE FROM logs
                WHERE created_at < NOW() - INTERVAL '%s days'
                """ % days
            )
            # Extract number of deleted rows from result string like "DELETE 123"
            deleted_count = int(result.split()[-1]) if result.split()[-1].isdigit() else 0
            return deleted_count

    async def insert_log(self, level, message, error_name=None, error_message=None,
                        error_stack=None, error_code=None, error_config=None,
                        error_response=None, context=None, user_info=None,
                        device_info=None):
        """Insert a new log entry"""
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO logs (
                    level, message, error_name, error_message, error_stack,
                    error_code, error_config, error_response, context,
                    user_info, device_info
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
                """,
                level,
                message,
                error_name,
                error_message,
                error_stack,
                error_code,
                error_config,
                error_response,
                context,
                user_info,
                device_info
            )


db = Database()
