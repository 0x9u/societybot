import json
from urllib.request import Request, urlopen

from env import WAVELINK_PASSWORD, WAVELINK_URI

# how to use:

# docker compose up -d
# docker logs societybot-lavalink
# -> go to the google.com/device link it prints and enter the code
#    (use a burner google account, NOT your main)
# run this and add the line it prints to .env

uri = WAVELINK_URI or "http://localhost:2333"

request = Request(f"{uri}/youtube", headers={"Authorization": WAVELINK_PASSWORD})
with urlopen(request) as response:
    token = json.load(response)["refreshToken"]

if token:
    print(f"YOUTUBE_REFRESH_TOKEN={token}")
else:
    print("Lavalink isn't signed in to youtube yet, check `docker logs societybot-lavalink` for the code.")
