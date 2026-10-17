from yaml import safe_load, safe_dump
import os
from pydantic import BaseModel, ConfigDict, Field, model_validator
from typing import Literal

MINUTES = 60


class TycoonConfig(BaseModel):
    # all collect time in seconds

    model_config = ConfigDict(from_attributes=True)
    name: str
    coins: int
    rate: int

    item_cost: int
    item_description: str
    item_level_requirement: int


# NOTE: `ItemConfig` overrides the items default config, e.g. price
class ItemConfig(BaseModel):
    # all collect time in seconds

    model_config = ConfigDict(from_attributes=True)
    id: str
    price: int
    level_requirement: int

class EmailConfig(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    email_host: str = "smtp.gmail.com"
    email_port: int = 587

class StatusConfig(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    type: Literal["playing", "streaming", "listening", "watching", "competing", "custom"] = "playing"
    name: str
    url: str | None = None

    @model_validator(mode="after")
    def check_streaming_url(self) -> "StatusConfig":
        if self.type == "streaming" and not self.url:
            raise ValueError(f"Streaming status '{self.name}' needs a url")
        return self

class Config(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    short_cooldown: int = 5
    medium_cooldown: int = 20
    long_cooldown: int = 40

    base_currency_reward: int = 1
    
    message_xp_reward : int = 5
    base_tycoon_xp_reward : int = 10
    base_rob_xp_reward : int = 5

    # TODO: USE STRING IDS, NOT SEQUENTIAL PLEASE

    # An item for each is generated

    # generates tycoon item via index in tycoon_items `tycoon_items_${index}`
    tycoon_items: list[TycoonConfig] = [
        TycoonConfig(name="Femboy", coins=10, rate=int(1.5*MINUTES), item_cost=10,
                     item_description="A femboy to aid your tycoon", item_level_requirement=1),
        TycoonConfig(name="Milk Farms", coins=50, rate=1*MINUTES, item_cost=50,
                     item_description="A milk farm to aid your tycoon", item_level_requirement=2),
        TycoonConfig(name="Cookie Factories", coins=75, rate=2*MINUTES, item_cost=75,
                     item_description="A cookie factory to aid your tycoon", item_level_requirement=3),
        TycoonConfig(name="Femboy Maid Cafes", coins=100, rate=5*MINUTES, item_cost=100,
                     item_description="A femboy maid cafe to aid your tycoon", item_level_requirement=4),
    ]

    items: list[ItemConfig] = []

    keywords: list[str] = [":3"]

    email_config :EmailConfig = EmailConfig();

    # discord statuses to rotate through, every `status_rotation_minutes`
    status_rotation_minutes : float = Field(default=5, gt=0)
    statuses : list[StatusConfig] = [
        StatusConfig(type="streaming", name="swag", url="https://www.youtube.com/watch?v=XYAHNJZ76is"),
    ]
    log_img_url : str = "https://media3.giphy.com/media/v1.Y2lkPTc5MGI3NjExamloY3ozdXRndXU2NG5lbzRpcGZkemJzYTA2bmw3bjRtZGdyNHdtMyZlcD12MV9pbnRlcm5hbF9naWZfYnlfaWQmY3Q9Zw/Zjo1U1Ru0k9qM/giphy.gif"

config: Config

# config is created if it doesn't exist
if not os.path.exists("config.yml"):
    with open("config.yml", "w") as f:
        safe_dump(Config().model_dump(), stream=f)

with open("config.yml", "r") as f:
    data: dict = safe_load(f)
    assert isinstance(data, dict)
    config = Config.model_validate(data)
