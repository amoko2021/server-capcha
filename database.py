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
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS verify (
                    user_id BIGINT PRIMARY KEY,
                    verified BOOLEAN DEFAULT FALSE,
                    pending_token TEXT
                )
            """)
        print("Tables created successfully!")

    async def set_pending_token(self, user_id: int, token: str):
        async with self.pool.acquire() as conn:
            await conn.execute("""
                UPDATE verify
                SET pending_token=$2
                WHERE user_id=$1
            """, user_id, token)

    async def get_pending_token(self, user_id: int):
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT pending_token FROM verify WHERE user_id=$1
            """, user_id)
            return row["pending_token"] if row else None

    async def set_verified(self, user_id: int):
        async with self.pool.acquire() as conn:
            await conn.execute("""
                UPDATE verify
                SET verified=TRUE, pending_token=NULL
                WHERE user_id=$1
            """, user_id)

    async def is_verified(self, user_id: int) -> bool:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT verified FROM verify WHERE user_id=$1
            """, user_id)
            return row["verified"] if row else False       

db = Database() 