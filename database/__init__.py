from env import MONGO_URI
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.server_api import ServerApi

from .users import UserDatabase, User, CooldownType
from .rubric import RubricDatabase, RubricConfig
from .verify import VerifyDatabase, VerifyConfig, \
    VerifyOTPConfig, VerifyNonOTPConfig, VerifiedUser
from .misc import MiscConfig, MiscDatabase, Permission, WelcomeMsg
from .society import SocietyDatabase, SocietyConfig, Transaction

from pydantic_core import ValidationError
import logging

SERVER_API_VERSION = "1"

class CoreDB:
    def __init__(self):
        assert MONGO_URI, "Missing MONGO_URI environment variable"
        self.client = AsyncIOMotorClient(MONGO_URI, server_api=ServerApi(SERVER_API_VERSION))
        
        # not too sure what to do with this standalone yet
        # maybe should be local instead?
        self.db = self.client["fembot"]
        
        #assert "users" in self.db, "Missing users collection"
        self.users = UserDatabase(self.client, self.db["users"], User)
        
        self.rubrics = RubricDatabase(self.client,
                                      self.db["rubrics"],
                                      RubricConfig)

        self.verify = VerifyDatabase(self.client,
                                     self.db["verify"],
                                     VerifyConfig)

        self.misc = MiscDatabase(self.client,
                                self.db["misc"],
                                MiscConfig)

        self.society = SocietyDatabase(self.client,
                                       self.db["society"], 
                                       SocietyConfig)
        
    async def init_db(self):
        await self.rubrics.remove_legacy_email()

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
           "VerifyConfig", "VerifyOTPConfig", "VerifyNonOTPConfig", "VerifiedUser", "RoleMentionConfig",
           "MiscConfig", "Permission", "WelcomeMsg", "SocietyConfig", "Transaction"]
