from env import MONGO_DB_NAME, MONGO_URI, REDIS_URL
from redis.asyncio import Redis
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.server_api import ServerApi

from .users import UserDatabase, User, CooldownType, LotteryDatabase, PokerEscrowDatabase, Pet
from .rubric import RubricDatabase, RubricConfig, MembershipRedisCache
from .verify import VerifyDatabase, VerifyConfig, \
    VerifyOTPConfig, VerifyNonOTPConfig, VerifiedUser
from .misc import MiscConfig, MiscDatabase, Permission, WelcomeMsg
from .society import SocietyDatabase, SocietyConfig, Transaction
from .portal import (PortalDatabase, PortalConfig, RequestDatabase, ContentRequest, RoomBooking,
                     PrintRequest, Claim, BankAccount, ExecDetails, ExecDetailsDatabase, AuditDatabase, AuditEntry,
                     AhegsEntry, AhegsMeeting)
from .collection import Collection
from .cache import RedisCache
from .antinuke import AntiNukeDatabase, AntiNukeConfig
from .reminders import ReminderDatabase, Reminder
from .qotd import QotdDatabase, QotdConfig
from .server_logs import ServerLogDatabase, LogConfig

import logging

SERVER_API_VERSION = "1"

class CoreDB:
    def __init__(self, uri: str | None = MONGO_URI, db_name: str = MONGO_DB_NAME):
        # uri/db_name are overridden by the integration tests to point at a throwaway database
        assert uri, "Missing MONGO_URI environment variable"
        self.client = AsyncIOMotorClient(uri, server_api=ServerApi(SERVER_API_VERSION))

        # not too sure what to do with this standalone yet
        # maybe should be local instead?
        self.db = self.client[db_name]
        
        self.users = UserDatabase(self.client, self.db["users"], User)
        self.lottery = LotteryDatabase(self.db["lottery"])
        self.poker = PokerEscrowDatabase(self.db["poker"])
        
        self.rubrics = RubricDatabase(self.client,
                                      self.db["rubrics"],
                                      RubricConfig)

        # short timeouts so a dead redis falls back to a cache miss instead of hanging commands
        redis = Redis.from_url(REDIS_URL, socket_timeout=1, socket_connect_timeout=1) if REDIS_URL.lower() != "none" else None
        # rubric memberships saved for verification lookups (encrypted)
        self.membership_cache = MembershipRedisCache(redis)
        # autocomplete history and slow lookups (freerooms, rubric member counts)
        self.cache = RedisCache(redis)

        self.verify = VerifyDatabase(self.client,
                                     self.db["verify"],
                                     VerifyConfig)

        self.misc = MiscDatabase(self.client,
                                self.db["misc"],
                                MiscConfig)

        self.society = SocietyDatabase(self.client,
                                       self.db["society"], 
                                       SocietyConfig)

        # ported from the society portal
        self.portal = PortalDatabase(self.client, self.db["portal"], PortalConfig)
        self.content_requests = RequestDatabase(self.client, self.db["content_requests"], ContentRequest)
        self.room_bookings = RequestDatabase(self.client, self.db["room_bookings"], RoomBooking)
        self.print_requests = RequestDatabase(self.client, self.db["print_requests"], PrintRequest)
        self.claims = RequestDatabase(self.client, self.db["claims"], Claim)
        self.bank_accounts = Collection[BankAccount, int](self.client, self.db["bank_accounts"], BankAccount)
        self.exec_details = ExecDetailsDatabase(self.client, self.db["exec_details"], ExecDetails)
        self.audit = AuditDatabase(self.client, self.db["audit"], AuditEntry)
        self.antinuke = AntiNukeDatabase(self.client, self.db["antinuke"], AntiNukeConfig)
        self.reminders = ReminderDatabase(self.client, self.db["reminders"], Reminder)
        self.qotd = QotdDatabase(self.client, self.db["qotd"], QotdConfig)
        self.server_logs = ServerLogDatabase(self.client, self.db["server_logs"], LogConfig)
        
    async def create_indexes(self):
        # existing indexes are left alone, so this is cheap on every start
        await self.reminders._col.create_index("due")
        await self.reminders._col.create_index("user_id")
        await self.users._col.create_index([("word_count", -1)])
        await self.audit._col.create_index([("guild_id", 1), ("at", -1)])
        for requests in (self.content_requests, self.room_bookings, self.print_requests, self.claims):
            await requests._col.create_index([("guild_id", 1), ("created_at", -1)])

    async def init_db(self):
        await self.create_indexes()
        await self.rubrics.remove_legacy_email()

        logging.info("Deleting all otps, don't worry this is fine")
        await self.verify._col.update_many({}, {"$set": {"otp": []}})

database = CoreDB()

__all__ = ["database", "User", "RubricConfig", "CooldownType",
           "VerifyConfig", "VerifyOTPConfig", "VerifyNonOTPConfig", "VerifiedUser", "Pet",
           "MiscConfig", "Permission", "WelcomeMsg", "SocietyConfig", "Transaction",
           "PortalConfig", "ContentRequest", "RoomBooking", "PrintRequest", "Claim", "BankAccount", "ExecDetails",
           "AuditEntry", "AhegsEntry", "AhegsMeeting"]
