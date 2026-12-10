# Deployment

## Run locally

With Docker and the Compose plugin installed, run this from the repo root.

```bash
DOMAIN=localhost docker compose up -d --build
docker compose ps
```

Open [board.localhost](https://board.localhost/health) and [hub.localhost](https://hub.localhost/health). To trust the local HTTPS certificate in your browser, export Caddy's root certificate and import it into your browser or OS trust store. For a terminal check, pass it directly to `curl`.

```bash
docker compose cp caddy:/data/caddy/pki/authorities/local/root.crt /tmp/ghostpaper-local-ca.crt
curl --cacert /tmp/ghostpaper-local-ca.crt https://board.localhost/health
curl --cacert /tmp/ghostpaper-local-ca.crt https://hub.localhost/health
docker compose down
```

## Deploy on AWS

Use Terraform 1.5 or later, AWS credentials for the target account, and a region with a default VPC and public default subnet. Push or merge the deployment files before deploying. The instance clones the public repository at `git_ref`, which defaults to `main`.

```bash
cd deploy/terraform
cp terraform.tfvars.example terraform.tfvars
terraform init
terraform apply
terraform output
```

The outputs include both HTTPS URLs and the instance ID. First boot builds the containers, and Caddy requests Let's Encrypt certificates for the Elastic IP's `sslip.io` hostnames. If Let's Encrypt hits a shared rate limit, Caddy can fall back to ZeroSSL. Allow a few minutes after `apply`, then verify both routes. [Caddy issuer fallback](https://caddyserver.com/docs/automatic-https#issuer-fallback)

```bash
curl -fsS "$(terraform output -raw board_url)/health"
curl -fsS "$(terraform output -raw hub_url)/health"
```

The main charges are one `t4g.small`, its 16 GB gp3 root disk, and one public IPv4 address. Use demo data and run `terraform destroy` from `deploy/terraform` after judging. Keep the local Terraform state until destroy finishes.

## Redeploy after merging to main

The instance has no SSH, no Systems Manager access and no IAM role, so nobody can log in to it. To deploy the latest `git_ref`, replace it. The Elastic IP and both URLs stay the same.

```bash
terraform apply -replace=aws_instance.web
```

This deletes the old disk, including its TLS certificates, so Caddy requests new ones. Let's Encrypt limits repeated certificates for the same hostname, so avoid replacing the instance many times in one day.

## Debug the first boot

Read the boot log from outside. AWS can take a few minutes to publish it.

```bash
aws ec2 get-console-output --region ap-south-1 --latest --output text \
  --instance-id "$(terraform output -raw instance_id)"
```

To deploy a different branch or tag, change `git_ref` in `terraform.tfvars` and run `terraform apply`.
