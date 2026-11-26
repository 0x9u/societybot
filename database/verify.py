from pydantic import (
    BaseModel,
    Field,
    ConfigDict,
    field_validator,
    field_serializer,
    computed_field,
    BeforeValidator,
    PlainSerializer,
)
from .collection import Collection
from pymongo import UpdateOne

from typing import Annotated, Any, TypeVar
from env import ENCRYPTION_KEY, INDEX_KEY
from cryptography.fernet import Fernet, InvalidToken
import hmac
import hashlib

import logging

# NOTE: only tests run without an encryption key, bot.py refuses to start without one
# NOTE: the way it works now, if the user edits an entry, all values
# NOTE: - even ones untouched - will be encrypted with a new timestamp, e.g. new value
fernet = Fernet(ENCRYPTION_KEY) if ENCRYPTION_KEY else None
index_key: bytes | None = bytes.fromhex(INDEX_KEY) if INDEX_KEY else None

def assert_string(v) -> str:
    if not isinstance(v, str):
        raise TypeError(f"Not a string: {v!r}, type: {type(v).__name__}")
    return v

def decrypt_field(v: Any) -> Any:
    if fernet is None:
        return v
    
    try:
        v = assert_string(v)
        return fernet.decrypt(v).decode()
    except TypeError:
        logging.warning(f"Expected an encrypted string but got {type(v).__name__}")
        return v
    except InvalidToken:
        # new values pass through here before saving, only a real token failing means trouble
        if v.startswith("gAAAA"):
            logging.error("Couldn't decrypt a saved field, ENCRYPTION_KEY may have changed")
        return v

def encrypt_field[T](v: T) -> T | str:
    if fernet is None:
        return v
    return fernet.encrypt(str(v).encode()).decode()

T = TypeVar("T")
# None stays None, not encrypted into "None"
Encrypted = Annotated[T, BeforeValidator(lambda v: v if v is None else decrypt_field(v)),
                      PlainSerializer(lambda v: v if v is None else encrypt_field(v))]
# empty values stored as is
EncryptedUnlessEmpty = Annotated[T, BeforeValidator(lambda v: decrypt_field(v) if v else v),
                                 PlainSerializer(lambda v: encrypt_field(v) if v else v)]

def blind_index(v: Any) -> str:
    """
        uses HMAC SHA-256 to avoid issue of unique encryption of fernet
    """
    if index_key is None:
        return v
    
    return hmac.new(index_key, str(v).encode(), hashlib.sha256).hexdigest()

class VerifiedUser(BaseModel):
    model_config = ConfigDict(from_attributes=True,
                              # ignore for indexes for now
                              # until I figure out a clean way to remove indexes
                              # before conversion
                              extra="ignore",
                              populate_by_name=True)

    user_id : int
    # note that names are case-insensitive
    name : Encrypted[str]
    email : Encrypted[str]

    @field_validator("user_id", mode="before")
    def parse_user_id(cls, v: Any) -> Any:
        return int(decrypt_field(v))

    @field_serializer("user_id")
    def encrypt_user_id(self, v: int) -> int | str:
        return encrypt_field(v)
    
    # INDEX

    @computed_field  # type: ignore[misc]
    @property
    def user_id_idx(self) -> str:
        return blind_index(self.user_id)

    @computed_field  # type: ignore[misc]
    @property
    def name_idx(self) -> str:
        # lowered cuz a hash cant be matched case insensitively, init_db rewrites old entries
        return blind_index(self.name.lower())

    @computed_field  # type: ignore[misc]
    @property
    def email_idx(self) -> str:
        # lowered like name_idx, older rows kept the case they were typed in
        return blind_index(self.email.lower())

class VerifyNonOTPConfig(VerifiedUser):
    pass

class VerifyOTPConfig(VerifiedUser):
    # no code stored, verify_otp recomputes it from user + email. old rows' otp key is ignored
    pass

class VerifyConfig(BaseModel):
    model_config = ConfigDict(from_attributes=True,
                              extra="forbid", populate_by_name=True)
    # guild id
    id: int = Field(alias="_id")
    
    # channel id for approving non-unsw members
    approval_channel_id: int

    # verified role to give members
    verify_role_id: int
    
    otp : list[VerifyOTPConfig] = Field(default_factory=list)
    non_otp : list[VerifyNonOTPConfig] = Field(default_factory=list)

    verified_users : list[VerifiedUser] = Field(default_factory=list)

    # keys of METHODS in cogs/server/verify.py
    disabled_methods : list[str] = Field(default_factory=list)

    # where /verify menu last posted so it can be greyed out or moved
    menu_channel_id : int | None = None
    menu_message_id : int | None = None

class VerifyDatabase(Collection[VerifyConfig]):
    async def get_settings(self, oid: int) -> VerifyConfig | None:
        # WARNING: never save what this returns w/ update_by_id, that would wipe the lists
        doc = await self._col.find_one({"_id": oid}, {"verified_users": 0, "otp": 0, "non_otp": 0})
        return VerifyConfig.model_validate(doc) if doc else None

    async def set_menu(self, oid: int, channel_id: int, message_id: int):
        await self._col.update_one({"_id": oid}, {"$set": {"menu_channel_id": channel_id, "menu_message_id": message_id}})

    async def set_method_enabled(self, oid: int, method: str, enabled: bool):
        await self._col.update_one({"_id": oid}, {("$pull" if enabled else "$addToSet"): {"disabled_methods": method}})

    async def set_settings(self, oid: int, verify_role_id: int, approval_channel_id: int):
        # only touch settings, rerunning setup must keep verified users
        await self._col.update_one({"_id": oid}, {
            "$set": {"verify_role_id": verify_role_id, "approval_channel_id": approval_channel_id},
            "$setOnInsert": {"otp": [], "non_otp": [], "verified_users": []},
        }, upsert=True)

    async def insert_verified_user(self, oid: int, verified_user: VerifiedUser) -> bool:
        # user_id is encrypted so dedupe on the blind index, double submit cant push twice
        res = await self._col.update_one({ "_id" : oid, "verified_users.user_id_idx" : {"$ne" : blind_index(verified_user.user_id)}}, {
            "$push" : {
                "verified_users" : verified_user.model_dump(by_alias=True)
            },
            # verifying any other way makes a pending non UNSW request moot
            "$pull" : {"non_otp" : {"user_id_idx" : blind_index(verified_user.user_id)}}
        })
        return res.modified_count > 0
    
    async def bulk_insert_verified_user(self, oid: int, verified_users: list[VerifiedUser]) -> bool:
        res = await self._col.bulk_write(
            [
                UpdateOne(
                    # user_id is encrypted so dedupe on the blind index
                    {"_id" : oid, "verified_users.user_id_idx" : {"$ne" : blind_index(user.user_id) } },

                    {
                        "$push" : {"verified_users" : user.model_dump(by_alias=True)},
                        "$pull" : {"non_otp" : {"user_id_idx" : blind_index(user.user_id)}}
                    }
                )
                for user in verified_users
            ],
        )
        
        return res.modified_count > 0

    async def get_verified_user_by_id(self, oid: int, user_id: int) -> VerifiedUser | None:
        doc = await self._col.find_one({"_id" : oid, "verified_users.user_id_idx" : blind_index(user_id) }, {"verified_users.$" : 1 })
        return VerifiedUser.model_validate(doc["verified_users"][0]) if doc and "verified_users" in doc else None

    async def get_verified_user_by_email(self, oid: int, email: str) -> VerifiedUser | None:
        doc = await self._col.find_one({"_id" : oid, "verified_users.email_idx" : blind_index(email.lower()) }, {"verified_users.$" : 1 })
        return VerifiedUser.model_validate(doc["verified_users"][0]) if doc and "verified_users" in doc else None

    async def get_verified_user_by_name(self, oid: int, name: str) -> VerifiedUser | None:
        doc = await self._col.find_one({"_id" : oid, "verified_users.name_idx" : blind_index(name.lower()) }, {"verified_users.$" : 1 })
        return VerifiedUser.model_validate(doc["verified_users"][0]) if doc and "verified_users" in doc else None

    async def update_verified_user(self, oid: int, verified_user: VerifiedUser) -> bool:
        # whole entry replaced so the name/email blind indexes stay in step
        res = await self._col.update_one({"_id": oid, "verified_users.user_id_idx": blind_index(verified_user.user_id)},
                                         {"$set": {"verified_users.$": verified_user.model_dump(by_alias=True)}})
        return res.matched_count > 0

    async def delete_verified_user(self, oid: int, user_id: int) -> bool:
        res = await self._col.update_one({"_id" : oid}, {
            "$pull" : {
                "verified_users" : {
                    "user_id_idx" : blind_index(user_id)
                }
            }
        })
        return res.modified_count > 0

    async def get_non_otp_by_id(self, oid: int, user_id : int) -> VerifyNonOTPConfig | None:
        doc = await self._col.find_one({"_id" : oid, "non_otp.user_id_idx" : blind_index(user_id)}, {"non_otp.$" : 1})
        return VerifyNonOTPConfig.model_validate(doc["non_otp"][0]) if doc and "non_otp" in doc else None

    async def insert_non_otp(self, oid: int, non_otp_config: VerifyNonOTPConfig) -> bool:
        res = await self._col.update_one({"_id" : oid}, { "$push" : { "non_otp": 
                                                                     non_otp_config.model_dump(by_alias=True) } })
        return res.modified_count > 0

    async def delete_non_otp_by_id(self, oid: int, user_id: int) -> bool:
        res = await self._col.update_one({"_id" : oid}, {
            "$pull" : {
                "non_otp" : {
                    "user_id_idx" : blind_index(user_id)
                }
            }
        })
        return res.modified_count > 0

    async def delete_all_non_otp(self, oid: int):
        await self._col.update_one({"_id": oid}, {"$set": {"non_otp": []}})

    async def get_otp_by_id(self, oid: int, user_id : int) -> VerifyOTPConfig | None:
        doc = await self._col.find_one({"_id" : oid, "otp.user_id_idx" : blind_index(user_id)}, {"otp.$" : 1})
        return VerifyOTPConfig.model_validate(doc["otp"][0]) if doc and "otp" in doc else None

    async def delete_otp_by_id(self, oid: int, user_id: int) -> bool:
        res = await self._col.update_one({"_id" : oid}, {
            "$pull" : {
                "otp" : {
                    "user_id_idx" : blind_index(user_id)
                }
            }
        })
        return res.modified_count > 0

    async def insert_otp(self, oid: int, otp_config : VerifyOTPConfig) -> bool:
        res = await self._col.update_one({"_id" : oid}, { "$push" : { "otp" : 
                                                                     otp_config.model_dump(by_alias=True)} })
        return res.modified_count > 0
