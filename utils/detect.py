from config import config
from functools import reduce

def get_keyword_count(content: str):
    return reduce(lambda x, y: x + content.count(y), config.keywords, 0)
