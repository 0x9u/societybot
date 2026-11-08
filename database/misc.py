from pydantic import BaseModel, Field, ConfigDict
from .collection import Collection
from enum import StrEnum
from typing import Any

class Permission(StrEnum):
    PERMISSION = "permission"
    RUBRIC = "rubric"
    VERIFY = "verify"
    SERVER_UTILS = "server_utils"
        
    # society
    ACCOUNTING = "accounting"
    EVENT = "event"
    # role for final say to things (e.g. committing to ledger)
    EXEC = "exec"
    # uploads finished graphics/blurbs for content requests
    MARKETING = "marketing"
    # file reimbursement claims through add_expense
    CLAIMS = "claims"

class WelcomeMsg(BaseModel):
    channel_id : int
    title : str
    content : str
    thumbnail_url: str | None = None
    image_url : str | None = None

class RoleMenu(BaseModel):
    channel_id : int
    title : str
    roles : dict[str, int] = Field(default_factory=dict) # emoji -> role id

class MiscConfig(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid", populate_by_name=True)
    id: int = Field(alias="_id")
    permissions : dict[str, list[Permission]] = Field(default_factory=dict)
    roles : dict[str, list[int]] = Field(default_factory=dict) # (role to be pinged) -> (roles)
    welcome_msg : WelcomeMsg | None = None
    leave_msg : WelcomeMsg | None = None
    role_menus : dict[str, RoleMenu] = Field(default_factory=dict) # message id -> menu
    rainbow_role_id : int | None = None # recoloured every hour
    honeypot_channel_id : int | None = None # anyone posting here is banned, catches spam bots
    # how /server_utils announce posts look
    announce_name : str | None = None
    announce_avatar_url : str | None = None
    level_up_cards : bool = False # post a picture when someone levels up
    auto_purge : dict[str, int] = Field(default_factory=dict) # channel id -> delete messages older than this many hours

class MiscDatabase(Collection[MiscConfig]):
    async def _upsert_fields(self, oid: int, fields: dict[str, Any]):
        await self._col.update_one(
            {"_id": oid},
            {
                "$set": fields,
                "$setOnInsert": MiscConfig(_id=oid).model_dump(by_alias=True, exclude={f.split(".")[0] for f in fields} | {"id"})
            },
            upsert=True
        )

    async def _pull_and_drop_empty(self, oid: int, path: str, value: Any) -> bool:
        async with await self._client.start_session() as session:
            session.start_transaction()
            try:
                res = await self._col.update_one(
                    {"_id": oid},
                    {"$pull": {path: value}},
                    session=session
                )

                modified = res.modified_count > 0

                if modified:
                    # removes roles array if empty
                    await self._col.update_one(
                        {"_id": oid, path: {"$size": 0}},
                        {"$unset": {path: ""}},
                        session=session
                    )
            except Exception:
                await session.abort_transaction()
                raise
            else:
                await session.commit_transaction()
                return modified

    async def add_permission_to_role(self, oid: int, role_id: int, permission: Permission):
        await self._col.update_one(
            {"_id": oid},
            {
                "$addToSet": {f"permissions.{role_id}":  permission.value},
                "$setOnInsert": MiscConfig(_id=oid).model_dump(by_alias=True, exclude={"permissions"})
            },
            upsert=True
        )

    async def remove_permission_from_role(self, oid: int, role_id: int, permission: Permission) -> bool:
        return await self._pull_and_drop_empty(oid, f"permissions.{role_id}", permission.value)

    async def cull_permissions_from_role(self, oid: int, role_id: int):
        await self._col.update_one(
            {"_id": oid},
            {"$unset" : {f"permissions.{role_id}": ""}}
        )
    
    async def add_permitted_role_id(self, oid: int, role_id: int, target_id: int):
        await self._col.update_one(
        {"_id": oid},
        {
            "$addToSet": {f"roles.{role_id}": target_id},
            "$setOnInsert": MiscConfig(_id=oid).model_dump
            (by_alias=True, exclude={"roles"})
        },
        #exclude = "roles" to prevent conflict for pymongo
        upsert=True
    )

    async def remove_permitted_role_id(self, oid: int, role_id: int, target_id: int) -> bool:
        return await self._pull_and_drop_empty(oid, f"roles.{role_id}", target_id)

    async def delete_role_config(self, oid: int, role_id: int) -> bool:
        res = await self._col.update_one(
            {"_id": oid},
            {"$unset": {f"roles.{role_id}": ""}}
        )
        return res.modified_count > 0

    async def set_rainbow_role(self, oid: int, role_id: int | None):
        await self._upsert_fields(oid, {"rainbow_role_id": role_id})

    async def set_honeypot(self, oid: int, channel_id: int | None):
        await self._upsert_fields(oid, {"honeypot_channel_id": channel_id})

    async def set_auto_purge(self, oid: int, channel_id: int, hours: int | None):
        if hours is None:
            await self._col.update_one({"_id": oid}, {"$unset": {f"auto_purge.{channel_id}": ""}})
        else:
            await self._upsert_fields(oid, {f"auto_purge.{channel_id}": hours})

    async def auto_purges(self) -> list[tuple[int, int, int]]:
        docs = await self._col.find({"auto_purge": {"$exists": True, "$ne": {}}}, {"auto_purge": 1}).to_list(length=None)
        return [(d["_id"], int(channel), hours) for d in docs for channel, hours in d["auto_purge"].items()]

    async def set_level_up_cards(self, oid: int, enabled: bool):
        await self._upsert_fields(oid, {"level_up_cards": enabled})

    async def set_announcer(self, oid: int, name: str | None, avatar_url: str | None):
        await self._upsert_fields(oid, {"announce_name": name, "announce_avatar_url": avatar_url})

    async def rainbow_roles(self) -> list[tuple[int, int]]:
        docs = await self._col.find({"rainbow_role_id": {"$ne": None}}, {"rainbow_role_id": 1}).to_list(length=None)
        return [(d["_id"], d["rainbow_role_id"]) for d in docs if d.get("rainbow_role_id")]

    async def create_role_menu(self, oid: int, message_id: int, menu: RoleMenu):
        await self._upsert_fields(oid, {f"role_menus.{message_id}": menu.model_dump()})

    async def set_role_menu_role(self, oid: int, message_id: int, emoji: str, role_id: int | None) -> bool:
        path = f"role_menus.{message_id}.roles.{emoji}"
        res = await self._col.update_one(
            {"_id": oid, f"role_menus.{message_id}": {"$exists": True}},
            {"$unset": {path: ""}} if role_id is None else {"$set": {path: role_id}})
        return res.matched_count > 0

    async def set_welcome_msg(self, oid: int, welcome_msg: WelcomeMsg | None, field: str = "welcome_msg"):
        # field is "welcome_msg" or "leave_msg", None removes it
        await self._upsert_fields(oid, {field: welcome_msg.model_dump() if welcome_msg else None})
