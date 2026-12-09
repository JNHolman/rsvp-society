# HashiCorp supply-chain precaution (HCSEC-2026-64)

- Retain the existing AWS 6.67.0 provider lock file (last changed 2026-10-04) and Terraform CLI 1.16.4 in CI.
- Require `terraform init -lockfile=readonly` locally and in CI; never regenerate lock hashes or use `init -upgrade` during the incident.
- Terraform Dependabot version updates and HashiCorp setup-action upgrades are paused. Review existing dependency PRs before merging. Resume only after the vendor lifts its precaution and the dependency changes are independently reviewed.
- Production deploy remains manual on main. It still uses existing AWS access-key secrets: migration to OIDC requires a separately verified IAM role and trust policy. Review CloudTrail for unusual API activity and rotate credentials if exposure is suspected.
- Vendor advisory: https://discuss.hashicorp.com/t/78844
