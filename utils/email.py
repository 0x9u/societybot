from env import EMAIL_SENDER, EMAIL_PASSWORD

import html
import smtplib
import ssl
from email.message import EmailMessage

from config import config

import logging
import re

EMAIL_REGEX = re.compile("^[^@]+@[^@]+\\.[^@]+$")

ZID_REGEX = re.compile("^z[0-9]{7}$")

UNSW_EMAIL_REGEX = re.compile(
    "^(z[0-9]{7}@ad\\.unsw\\.edu\\.au|"
    "(z[0-9]{7}|([a-z_]+(\\.[a-z_]+)?))"
    "@(student\\.)?unsw\\.edu\\.au)$")

def send_unsw_verify_email(otp: str, recipient_email : str, server_name : str) -> bool:
    """
    Sends an email using the UNSW verification template
    
    Parameters:
     - otp : str
         One time code for verification
     - recipient_email: str
         Recipient's email
     - server_name: str
         Name of the server
    
    Returns:
     - bool (Whether request was successful or not)
    """
    
    msg = EmailMessage()
    msg["Subject"] = f"Verification Code for {server_name}"
    msg["From"] = EMAIL_SENDER
    msg["To"] = recipient_email
    msg.set_content(
        f"Your verification code for {server_name} is: {otp}\n\n"
        "Click \"Enter OTP\" on the message the bot sent you in Discord and type this code.\n"
        "It expires in 5 minutes."
    )
    msg.add_alternative(
        f"<p>Your verification code for {html.escape(server_name)} is:</p>"
        f"<h1>{otp}</h1>"
        "<p>Click <b>Enter OTP</b> on the message the bot sent you in Discord and type this code. "
        "It expires in 5 minutes.</p>",
        subtype="html"
    )
    
    try:
        with smtplib.SMTP(config.email_config.email_host,
                          config.email_config.email_port, timeout=30) as server:
            server.starttls(context=ssl.create_default_context())
            assert EMAIL_SENDER and EMAIL_PASSWORD, "EMAIL_SENDER and EMAIL_PASSWORD must be set"
            server.login(EMAIL_SENDER, EMAIL_PASSWORD)
            refused = server.send_message(msg)
            if refused:
                logging.error("Email to the recipient was refused")
                return False
        return True
    except Exception as e:
        logging.error(f"Error sending email: {e}")
        return False
