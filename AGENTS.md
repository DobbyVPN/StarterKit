# Installing StarterKit for one seller

Use the public README and [seller runbook](docs/seller.md). Distinguish the seller's bot VPS from the provider's VPN machines. Use one fresh deployment, database, bot and monitoring group per VPN set.

1. Establish scope before connecting. For a local assessment use only synthetic data, `sh scripts/test-install.sh` and the offline tests. Do not start a tunnel, contact Telegram, change a server or activate billing during an assessment.
2. On the approved Linux bot host run `sh scripts/preflight.sh`. Check for an existing installation, occupied container names, disk and RAM. Stop on a collision. Preserve existing volumes and overrides. Never reuse another seller's database.
3. Collect the service name, support contact, owner Telegram ID and required integrations. Have the owner supply the token privately on the host. Never put secrets, links, private configuration, customer data or unfiltered logs in Git, chat, shell history or the build context.
4. Use the installer. Only share the generated public key with the provider. Wait for a dedicated account list and verified connection parameters before enabling SFTP. A replacement list can revoke other accounts. Never test delivery with an empty list.
5. For monitoring follow monitoring/README.md. Keep the bot token out of the probe. Have the owner confirm the destination privately. Do not improvise expected exits or add a different seller's set.
6. Run `sh scripts/doctor.sh`. Report unverified parts separately. Test one authorized account, matching access and expiry, renewal, revocation and preservation of existing provider users. Check alerts and recovery on simulated incidents with permission. Never make a real payment, register income or issue a receipt as a smoke test.
7. For rollback stop the affected services, preserve data, and restore the prior image, configuration and compatible schema from the deployment backup. Coordinate list restoration with the provider. Never use volume deletion for a live deployment.
