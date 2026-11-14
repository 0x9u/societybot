from config import config

def get_keyword_count(content: str):
    return sum(content.count(k) for k in config.keywords)
