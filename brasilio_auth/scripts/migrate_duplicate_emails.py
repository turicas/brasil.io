import csv

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Count, Q
from django.db.models.functions import Lower, Trim
from tqdm import tqdm

from api.models import Token
from covid19.models import StateSpreadsheet

User = get_user_model()


def migrate_duplicate_emails(filepath=None):
    filepath = filepath or "/data/duplicate_email_users.csv"

    users = User.objects.annotate(email_lower_trim=Lower(Trim("email")))
    duplicate_emails = (
        users.values("email_lower_trim")
        .annotate(cnt=Count("email_lower_trim"))
        .filter(~Q(email_lower_trim=""), cnt__gt=1)
    )

    with open(filepath, mode="w") as fobj:
        writer = csv.DictWriter(
            fobj,
            fieldnames=[
                "first_joined_username",
                "first_joined_userid",
                "later_joined_username",
                "later_joined_userid",
                "email",
            ],
        )
        writer.writeheader()

        for duplicate_email in tqdm(duplicate_emails):
            email_lower_trim = duplicate_email["email_lower_trim"]
            with transaction.atomic():
                duplicate_users = list(
                    users.select_for_update().filter(email_lower_trim=email_lower_trim).order_by("date_joined", "pk")
                )
                if len(duplicate_users) < 2:
                    continue
                first_joined_user, *last_joined_users = duplicate_users
                duplicate_ids = [user.pk for user in last_joined_users]

                writer.writerows(
                    [
                        {
                            "first_joined_username": first_joined_user.username,
                            "first_joined_userid": first_joined_user.id,
                            "later_joined_username": lj.username,
                            "later_joined_userid": lj.id,
                            "email": email_lower_trim,
                        }
                        for lj in last_joined_users
                    ]
                )

                Token.objects.filter(user_id__in=duplicate_ids).update(user=first_joined_user)
                StateSpreadsheet.objects.filter(user_id__in=duplicate_ids).update(user=first_joined_user)
                User.objects.filter(pk__in=duplicate_ids).delete()

                # Só depois de apagar as duplicatas, senão a checagem de unicidade de e-mail barra o save.
                first_joined_user.email = email_lower_trim
                first_joined_user.save()


def run():
    migrate_duplicate_emails()
