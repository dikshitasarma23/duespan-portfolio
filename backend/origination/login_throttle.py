from django.db import connection
from django.utils.crypto import salted_hmac


def exceeded_login_limit(request, username):
    # Caddy replaces forwarding headers. Direct clients must never reach Django.
    address = request.META.get("HTTP_X_FORWARDED_FOR") or request.META.get("REMOTE_ADDR", "")
    account_key = "account:" + salted_hmac("duespan.login.account", username.casefold(), algorithm="sha256").hexdigest()
    network_key = "network:" + salted_hmac("duespan.login.network", address, algorithm="sha256").hexdigest()

    # Each statement locks the account before the network. PostgreSQL serializes
    # conflicts across Django processes and the database clock defines the window.
    with connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO origination_loginthrottle AS bucket (key, window_start, attempts)
            SELECT dimension.key, statement_timestamp(), 1
            FROM (VALUES (%s), (%s)) AS dimension(key)
            ORDER BY dimension.key
            ON CONFLICT (key) DO UPDATE SET
                window_start = CASE WHEN bucket.window_start + interval '60 seconds' <= EXCLUDED.window_start
                                    THEN EXCLUDED.window_start ELSE bucket.window_start END,
                attempts = CASE WHEN bucket.window_start + interval '60 seconds' <= EXCLUDED.window_start THEN 1
                                ELSE LEAST(bucket.attempts + 1, 41) END
            RETURNING key, attempts
            """,
            [account_key, network_key],
        )
        counts = dict(cursor.fetchall())
    return counts[account_key] > 8 or counts[network_key] > 40
