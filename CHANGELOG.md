# StarterKit

## 0.3.0

- Offer longer free trials with promo codes. New trials start when the customer taps the trial button.
- Ad link reports count issued trials and exclude test payments from buyer counts and revenue.
- The admin dashboard and bot settings show the installed StarterKit version even when the build tag is missing or outdated.
- Customers can open the terms and privacy policy with buttons. Only `/start` remains in the customer command menu.
- The bot retries startup after temporary Telegram errors and logs which step failed.

Back up the database before upgrading from 0.2.0. Trial promo codes require migration 0044.

## 0.2.0

- Customers with an active subscription can receive DobbyVPN release notifications and turn them off in the menu.
- The owner receives separate notifications about new StarterKit releases.
- This update requires migration 0043.

## 0.1.0

- Initial release with sales and manual access modes.
