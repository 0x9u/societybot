from typing import Optional
from pydantic import BaseModel, Field, ConfigDict
from .collection import Collection
from bson import ObjectId
from pymongo.collation import Collation

class VerifyOTPConfig(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid", populate_by_name=True)

    # user id
    user_id : int
    name : str
    email : str
    otp : str

class VerifyNonOTPConfig(BaseModel):
    model_config = ConfigDict(from_attributes=True,
                              extra="forbid",
                              populate_by_name=True)

    user_id : int
    name : str
    email : str

class VerifiedUser(BaseModel):
    model_config = ConfigDict(from_attributes=True,
                              extra="forbid",
                              populate_by_name=True)

    user_id : int
    # note that names are case-insensitive
    name : str
    email : str

class VerifyConfig(BaseModel):
    model_config = ConfigDict(from_attributes=True,
                              extra="forbid", populate_by_name=True)
    # guild id
    id: int = Field(alias="_id")
    
    # channel id for approving non-unsw members
    approval_channel_id: int

    # verified role to give members
    verify_role_id: int
    
    otp : list[VerifyOTPConfig] = []
    non_otp : list[VerifyNonOTPConfig] = []

    # TODO: auto give verified role if member leaves and joins back
    verified_users : list[VerifiedUser] = []

class VerifyDatabase(Collection[VerifyConfig]):
    async def insert_verified_user(self, oid: ObjectId, verified_user: VerifiedUser) -> bool:
        res = await self._col.update_one({ "_id" : oid}, {
            "$push" : {
                "verified_users" : verified_user.model_dump(by_alias=True)
            }
        })
        return res.modified_count > 0

    async def get_verified_user_by_id(self, oid: ObjectId, user_id: int) -> Optional[VerifiedUser]:
        doc = await self._col.find_one({"_id" : oid, "verified_users.user_id" : user_id }, {"verified_users.$" : 1 })
        return VerifiedUser.model_validate(doc["verified_users"][0]) if doc and "verified_users" in doc else None

    async def get_verified_user_by_email(self, oid: ObjectId, email: str) -> Optional[VerifiedUser]:
        doc = await self._col.find_one({"_id" : oid, "verified_users.email" : email }, {"verified_users.$" : 1 })
        return VerifiedUser.model_validate(doc["verified_users"][0]) if doc and "verified_users" in doc else None

    async def get_verified_user_by_name(self, oid: ObjectId, name: str, case_sensitive: bool = False) -> Optional[VerifiedUser]:
        doc = await self._col.find_one({"_id" : oid, "verified_users.name" : name }, {"verified_users.$" : 1 },
                                       collation=(Collation(locale="en", strength=2) if case_sensitive else None))
        return VerifiedUser.model_validate(doc["verified_users"][0]) if doc and "verified_users" in doc else None

    async def delete_verified_user(self, oid: ObjectId, user_id: int) -> bool:
        res = await self._col.update_one({"_id" : oid}, {
            "$pull" : {
                "verified_users" : {
                    "user_id" : user_id
                }
            }
        })
        return res.modified_count > 0

    async def get_non_otp_by_id(self, oid: ObjectId, user_id : int) -> Optional[VerifyNonOTPConfig]:
        doc = await self._col.find_one({"_id" : oid, "non_otp.user_id" : user_id}, {"non_otp.$" : 1})
        return VerifyNonOTPConfig.model_validate(doc["non_otp"][0]) if doc and "non_otp" in doc else None

    async def insert_non_otp(self, oid: ObjectId, non_otp_config: VerifyNonOTPConfig) -> bool:
        res = await self._col.update_one({"_id" : oid}, { "$push" : { "non_otp": 
                                                                     non_otp_config.model_dump(by_alias=True) } })
        return res.modified_count > 0

    async def delete_non_otp_by_id(self, oid: ObjectId, user_id: int) -> bool:
        res = await self._col.update_one({"_id" : oid}, {
            "$pull" : {
                "non_otp" : {
                    "user_id" : user_id
                }
            }
        })
        return res.modified_count > 0

    async def get_otp_by_id(self, oid: ObjectId, user_id : int) -> Optional[VerifyOTPConfig]:
        doc = await self._col.find_one({"_id" : oid, "otp.user_id" : user_id}, {"otp.$" : 1})
        return VerifyOTPConfig.model_validate(doc["otp"][0]) if doc and "otp" in doc else None

    async def delete_otp_by_id(self, oid: ObjectId, user_id: int) -> bool:
        res = await self._col.update_one({"_id" : oid}, {
            "$pull" : {
                "otp" : {
                    "user_id" : user_id
                }
            }
        })
        return res.modified_count > 0

    async def insert_otp(self, oid: ObjectId, otp_config : VerifyOTPConfig) -> bool:
        res = await self._col.update_one({"_id" : oid}, { "$push" : { "otp" : 
                                                                     otp_config.model_dump(by_alias=True)} })
        return res.modified_count > 0
