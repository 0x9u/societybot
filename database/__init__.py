from env import MONGO_URI
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.server_api import ServerApi

from .users import UserDatabase, User, CooldownType
from .rubric import RubricDatabase, RubricConfig
from .verify import VerifyDatabase, VerifyConfig, \
    VerifyOTPConfig, VerifyNonOTPConfig, VerifiedUser
from .role_mention import RoleMentionConfig, RoleMentionDatabase

from motor.motor_asyncio import (
    AsyncIOMotorCollection,
)

SERVER_API_VERSION = "1"

class CoreDB:
    def __init__(self):
        assert MONGO_URI, "Missing MONGO_URI environment variable"
        self.client = AsyncIOMotorClient(MONGO_URI, server_api=ServerApi(SERVER_API_VERSION))
        
        # not too sure what to do with this standalone yet
        # maybe should be local instead?
        self.db = self.client["fembot"]
        
        #assert "users" in self.db, "Missing users collection"
        self.users = UserDatabase(self.db["users"], User)
        
        self.rubrics = RubricDatabase(self.db["rubrics"], RubricConfig)

        self.verify = VerifyDatabase(self.db["verify"],
            VerifyConfig)
        
        self.role_mention = RoleMentionDatabase(self.db["role_mention"],
            RoleMentionConfig)
        
    async def init_db(self):
        pass
        # no longer used since its global for all arrays and not per array
        
        #verify_col: AsyncIOMotorCollection = self.db.verify
        #await verify_col.create_index("verified_users.user_id", unique=True, sparse=True)
        #await verify_col.create_index("otp.user_id", unique=True, sparse=True)
        #await verify_col.create_index("non_otp.user_id", unique=True, sparse=True)

database = CoreDB()

__all__ = ["database", "User", "RubricConfig", "CooldownType",
           "VerifyConfig", "VerifyOTPConfig", "VerifyNonOTPConfig", "VerifiedUser", "RoleMentionConfig"]
