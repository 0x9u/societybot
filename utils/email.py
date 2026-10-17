from env import EMAIL_SENDER, EMAIL_PASSWORD

import smtplib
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

class EmailSendError(Exception):
    pass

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
    msg.set_content(f"""
        Verification Code: {otp}
        This code expires in 5 minutes.
        Run /verify confirm {otp} to verify yourself!
    """, subtype="plain")
    msg.add_alternative(f"""
        <h1>
            Verification Code: <b>{otp}</b>
        </h1>
        <br>
        <p>
            This code expires in 5 minutes.
            Run <code>/verify confirm {otp}</code> to verify yourself!
        </p>
    """, subtype="html")
    
    try:
        with smtplib.SMTP(config.email_config.email_host,
                          config.email_config.email_port) as server:
            server.starttls()
            assert EMAIL_SENDER and EMAIL_PASSWORD, "EMAIL_SENDER and EMAIL_PASSWORD must be set"
            server.login(EMAIL_SENDER, EMAIL_PASSWORD)
            refused = server.send_message(msg)
            if refused:
                raise EmailSendError(f"Failed to send email to {recipient_email}")
        return True
    except Exception as e:
        logging.error(f"Error sending email: {e}")
        return False
