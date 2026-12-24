# AWS pilot runbook

No infrastructure is created by downloading the project. Deployment incurs AWS charges for resources including compute, IPv4, storage, backups and monitoring. Set a budget first. Use a dedicated sandbox and fictional data.

## Provision

1. In the AWS CloudFormation console choose the target region, for example Mumbai (ap-south-1). Create a stack using deploy/stack.yaml. Supply a VPC, a public subnet in that VPC with an internet gateway route, an existing EC2 key pair and your own public IPv4 with /32 for SSH. Use the default Ubuntu image parameter if available in this region or supply an equivalent Ubuntu 24.04 amd64 SSM parameter name. Review IAM creation and costs. The template opens ports 80 and 443 publicly. Restrict 443 to pilot testers before using accounts. Allow certificate validation on 80.
2. Wait for CREATE_COMPLETE. Record IP, TableName and Region from Outputs. Point a domain A record at IP. Remove conflicting AAAA records. Wait until public DNS resolves. The instance profile allows GetItem, Query and PutItem on this table only. No AWS keys belong in the application. A CloudWatch status alarm and DynamoDB point-in-time recovery are configured in the stack.
3. From the parent of a freshly extracted project, transfer the source with your own key and IP. Verify the host key. Do not copy a local database or personal environment files.

    ```sh
    scp -i key.pem -r BloodBridge ubuntu@IP:~/
    ssh -i key.pem ubuntu@IP
    cd BloodBridge
    sudo bash deploy/install.sh blood.example.org TABLE_NAME ap-south-1 operator@example.org
    ```

Replace the example domain, table, region and certificate contact. Run on a fresh dedicated instance only. Installation replaces the default Nginx site, uses standalone Certbot, creates a service user and writes a private random session key. Certificate renewal briefly stops Nginx. If setup fails after creating /etc/bloodbridge.env, inspect the error and resume the outstanding commands manually with the existing secret.

4. Set the centre details with sudoedit /etc/bloodbridge.env. Add a line like `BB_CENTRE="Example Centre, Tirupati · Front desk 0000000000"` using your approved contact. Restart and create the first admin using the same environment and service identity.

    ```sh
    sudo systemctl restart bloodbridge
    sudo bash -c 'set -a; source /etc/bloodbridge.env; cd /opt/bloodbridge; exec runuser -u bloodbridge --preserve-environment -- venv/bin/python -m flask --app app create-admin'
    ```

The Flask CLI prompts for the email and password. Protect the root-owned environment file and use shell-safe quoted values. Use HTTPS to sign in. Setting BB_TABLE turns on secure session cookies. Leave BB_TABLE unset for local HTTP development.

## Acceptance checks to run on AWS

- Run `sudo nginx -t`, `sudo systemctl status nginx bloodbridge`, `curl -I http://YOUR_DOMAIN` and `curl -fsS https://YOUR_DOMAIN/health`. Expect HTTPS redirection and JSON status ok. Check that 8000 is inaccessible externally. Schedule `sudo certbot renew --dry-run` during a maintenance window.
- Verify the role in IAM Policy Simulator for the target table. Allow GetItem, Query and PutItem. Check denial of DeleteTable, Scan and unrelated table access. Repeat the README walkthrough, verify the resulting records and restart the service to confirm persistence. Test two concurrent operators selecting the same unit and verify only one succeeds.
- Inspect CloudWatch EC2 StatusCheckFailed and CPUUtilization plus DynamoDB ThrottledRequests and SystemErrors. Attach a confirmed SNS notification action to the alarm and test delivery. It has no default subscriber. Add external HTTPS uptime checks. Inspect `sudo journalctl -u bloodbridge -n 60` and Nginx errors on the instance. Do not publish logs containing personal details.
- Record response times, failures, region, IAM checks and redacted screenshots. Restore a test backup to an isolated table and verify record counts before relying on backups. No live AWS results are claimed.
- For updates first snapshot and test in staging. Copy reviewed application files to /opt/bloodbridge, reinstall requirements using its venv, restart bloodbridge and repeat health checks. Keep the previous version for rollback.
- For teardown remove DNS and delete the stack. DynamoDB is retained deliberately. Review retained data, backups and ongoing charges with the owner.

References: [DynamoDB transactions and IAM](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/transaction-apis-iam.html) and [transaction API](https://docs.aws.amazon.com/amazondynamodb/latest/APIReference/API_TransactWriteItems.html).
