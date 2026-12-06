"""
Motor async MongoDB client for OpenMNC backend.
"""

import os
import asyncio
import certifi
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase
from dotenv import load_dotenv

load_dotenv()

MONGODB_URI: str = os.getenv("MONGODB_URI", "mongodb://localhost:27017/openmnc")
DB_NAME: str = "openmnc"

_client: AsyncIOMotorClient | None = None


def get_client() -> AsyncIOMotorClient:
    global _client
    if _client is None:
        kwargs = {}
        if "mongodb+srv://" in MONGODB_URI or "ssl=true" in MONGODB_URI.lower() or "tls=true" in MONGODB_URI.lower():
            kwargs["tlsCAFile"] = certifi.where()
        _client = AsyncIOMotorClient(MONGODB_URI, **kwargs)
    return _client


def get_database() -> AsyncIOMotorDatabase:
    return get_client()[DB_NAME]


def get_collection(name: str):
    return get_database()[name]


async def init_indexes() -> None:
    """Build each independent index even if legacy content blocks another one."""
    db=get_database()
    definitions=[
        ('services','slug',{'unique':True}),('services','order',{}),
        ('blogs','slug',{'unique':True}),('blogs',[('is_published',1),('created_at',-1)],{}),
        ('employees','email',{'unique':True}),
        ('employee_documents',[('employee_id',1),('kind',1)],{'unique':True}),
        ('employee_rewards',[('employee_id',1),('created_at',-1)],{}),
        ('job_applications',[('candidate_email',1),('tracking_hash',1)],{}),
        ('notification_events',[('status',1),('created_at',1)],{}),
        ('mail_log',[('event_id',1),('recipient',1)],{'unique':True,'sparse':True}),
        ('lead_messages',[('lead_id',1),('created_at',1)],{}),
        ('lead_messages','inbound_message_id',{'unique':True,'partialFilterExpression':{'inbound_message_id':{'$type':'string'}}}),
        ('careers','is_active',{}),
        ('site_settings','key',{'unique':True,'partialFilterExpression':{'key':{'$type':'string'}},'name':'public_setting_key_unique'}),
    ]
    for collection,keys,options in definitions:
        try:
            await db[collection].create_index(keys,**options)
        except Exception as error:
            print(f'[DB Index] {collection}: {type(error).__name__}; inspect legacy index or duplicate records.')


async def connect_db() -> None:
    """Call on app startup to verify connection."""
    try:
        client = get_client()
        # Ping to verify connection with a short timeout so the app can still boot
        await asyncio.wait_for(client.admin.command("ping"), timeout=8.0)
        print(f"[DB] Connected to MongoDB — database: {DB_NAME}")
        await init_indexes()
    except Exception as e:
        print(f"[DB WARNING] Initial MongoDB ping failed: {e}")
        print("[DB NOTE] Server will continue running. Please ensure your MongoDB Atlas IP Access List includes 0.0.0.0/0 (Allow access from anywhere).")


async def close_db() -> None:
    """Call on app shutdown to close connection."""
    global _client
    if _client is not None:
        _client.close()
        _client = None
        print("[DB] MongoDB connection closed.")
