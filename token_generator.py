from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = [
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/forms.body",
    "https://www.googleapis.com/auth/forms.responses.readonly",
]

# how to use:

# Google Auth Platform -> Clients -> Create client (Desktop)
# -> download JSON

# Go to audience -> add test user (user account we want to use)
# or publish app

flow = InstalledAppFlow.from_client_secrets_file("client-secret.json", SCOPES)
creds = flow.run_local_server(port=0)

with open("token.json", "w") as f:
    f.write(creds.to_json())

print("token.json written")
