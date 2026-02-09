from yaml import safe_load, safe_dump
import os
from pydantic import BaseModel, ConfigDict

# todo: fix yaml, outputting json

class Config(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    
    short_cooldown : int = 5
    medium_cooldown : int = 20
    long_cooldown : int = 40
    
    base_currency_reward: int = 1
    
    keywords : list[str] = [ ":3" ]

config : Config

# config is created if it doesn't exist
if not os.path.exists("config.yml"):
    with open("config.yml", "w") as f:
        safe_dump(Config().model_dump(), stream=f)

with open("config.yml", "r") as f:
    data : dict = safe_load(f)
    assert isinstance(data, dict)
    config = Config.model_validate(data)
