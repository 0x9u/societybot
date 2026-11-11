from env import MONGO_DB_NAME, MONGO_URI, REDIS_URL
from redis.asyncio import Redis
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.server_api import ServerApi

from .users import UserDatabase, User, CooldownType, LotteryDatabase, PokerEscrowDatabase, Pet
from .rubric import RubricDatabase, RubricConfig, MembershipRedisCache
from .verify import VerifyDatabase, VerifyConfig, \
    VerifyOTPConfig, VerifyNonOTPConfig, VerifiedUser, encrypt_field, needs_encrypting
from .misc import MiscConfig, MiscDatabase, Permission, WelcomeMsg
from .society import SocietyDatabase, SocietyConfig, Transaction
from .portal import (PortalDatabase, PortalConfig, RequestDatabase, ContentRequest, RoomBooking,
                     PrintRequest, Claim, BankAccount, ExecDetails, ExecDetailsDatabase, AuditDatabase, AuditEntry,
                     AhegsEntry, AhegsMeeting, BOOKING_CONTACT_FIELDS)
from .collection import Collection
from .antinuke import AntiNukeDatabase, AntiNukeConfig
from .reminders import ReminderDatabase, Reminder
from .qotd import QotdDatabase, QotdConfig
from .server_logs import ServerLogDatabase, LogConfig

from pydantic_core import ValidationError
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

        # rubric memberships saved for verification lookups (encrypted)
        self.membership_cache = MembershipRedisCache(Redis.from_url(REDIS_URL) if REDIS_URL.lower() != "none" else None)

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
        
    async def encrypt_old_personal_data(self):
        # saved before these fields were encrypted, anything already encrypted is skipped
        for col, fields in ((self.room_bookings._col, BOOKING_CONTACT_FIELDS), (self.claims._col, ("claimant_name",))):
            async for doc in col.find({}):
                plain = {f: encrypt_field(doc[f]) for f in fields if needs_encrypting(doc.get(f))}
                if plain:
                    await col.update_one({"_id": doc["_id"]}, {"$set": plain})
        async for doc in self.society._col.find({}, {"transactions": 1}):
            plain = {f"transactions.{tid}.person": encrypt_field(t["person"])
                     for tid, t in doc.get("transactions", {}).items() if needs_encrypting(t.get("person"))}
            if plain:
                await self.society._col.update_one({"_id": doc["_id"]}, {"$set": plain})

    async def init_db(self):
        await self.rubrics.remove_legacy_email()
        await self.encrypt_old_personal_data()

        # delete all otps
        logging.info("Deleting all otps, don't worry this is fine")
        try:
            verified_configs = await self.verify.get_all()
            for verified_config in verified_configs:
                verified_config.otp = []
                await self.verify.update_by_id(verified_config.id, verified_config)
        except ValidationError as e:
            logging.error("Validation failed, this is most likely because ENCRYPTION KEY and INDEX KEY are missing")
            logging.error(e)

database = CoreDB()

__all__ = ["database", "User", "RubricConfig", "CooldownType",
           "VerifyConfig", "VerifyOTPConfig", "VerifyNonOTPConfig", "VerifiedUser", "Pet",
           "MiscConfig", "Permission", "WelcomeMsg", "SocietyConfig", "Transaction",
           "PortalConfig", "ContentRequest", "RoomBooking", "PrintRequest", "Claim", "BankAccount", "ExecDetails",
           "AuditEntry", "AhegsEntry", "AhegsMeeting"]
