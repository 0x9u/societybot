from mailersend import MailerSendClient, EmailBuilder

from env import MAILERSEND_API_KEY
from config import config

import re

EMAIL_REGEX = re.compile("^[^@]+@[^@]+\\.[^@]+$")

UNSW_EMAIL_REGEX = re.compile(
    "^(z[0-9]{7}@ad\\.unsw\\.edu\\.au|"
    "([a-zA-Z_]+\\.[a-zA-Z_]+|[a-zA-Z_]+)"
    "@(student\\.)?unsw\\.edu\\.au)$")

# TODO: find free SMTP server

_client = MailerSendClient(api_key=MAILERSEND_API_KEY)

def send_unsw_verify_email(otp: str, recipient_email : str, server_name : str):
    """
    Sends an email using the UNSW verification template
    
    Parameters
    otp : str
        One time code for verification
    recipient_email: str
        Recipient's email
    server_name: str
        Name of the server
    
    @returns: bool (Whether request was successful or not)
    """

    email = EmailBuilder().from_email(
        config.email_config.sender_email,
        config.email_config.sender_name
    ).to(recipient_email).subject(f"Verification Code for {server_name}") \
    .html(
    f"""
        <h1>
            Verification Code: <b>{otp}</b>
        </h1>
        <br>
        <p>
            This code expires in 5 minutes.
            Run <code>/verify confirm {otp}</code> to verify yourself!
        </p>
    """).build()

    response = _client.emails.send(email)
    
    return response.success

