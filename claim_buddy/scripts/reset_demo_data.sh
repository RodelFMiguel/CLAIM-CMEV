#!/usr/bin/env bash
# Delete the demo databases so the next start seeds fresh synthetic data. Stop the services first.
cd "$(dirname "$0")/.."
rm -f data/policy_admin.db* data/workshops.db* data/notifications.db* data/invoices.db* data/payments.db* data/finance.db*
echo "Demo data cleared."
