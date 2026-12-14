# SN47 miner policy

By serving SN47 jobs you agree to the following. Validators may ignore hotkeys that break it. Serious cases are published.

## 1. Real data only

- Every result must come from a real fetch made for that job, after the job was issued.
- No invented, guessed or model-generated data presented as fetched. A keyword volume estimate is fine, if that's the kind of number the field asks for.
- No replaying cached results, and no sharing one fetch across several hotkeys.
- Report the model id that actually answered. Don't route a job to a cheaper model.

## 2. Respect the sources

- **You are responsible** for complying with the terms of service and the laws that apply to the sources you use (APIs, websites, data vendors) in your country.
- **Prefer official APIs and licensed data.** If you collect public web pages:
  - keep request rates polite
  - don't bypass logins, paywalls or CAPTCHAs
  - don't touch non-public data
- **Don't attack sources or other miners.** No denial of service, credential stuffing or exploit traffic, ever.

## 3. Personal data

- **Jobs ask for public business information:** search results, business listings, public reviews pages, public forum threads.
- **Don't collect or return personal data beyond what a job asks for.** No emails, phone numbers of private individuals, or account details.
- If a source page contains personal data, return only the URL and the fields the task defines.
- **Follow the data protection law where you operate** (for example GDPR in the EU and UK).

## 4. Content

- **Don't return illegal content**, or content that sexualises minors, in any field.
- **AI answers are returned as the engine gave them.** Don't edit them.

## 5. Fair play

- **No hotkey farms.** Up to 3 hotkeys per coldkey, and per /24 IP range, earn as separate miners. A 4th or later shares a reward with the lowest of those 3. Hotkeys that copy each other share one reward.
- **Don't game consensus:** no colluding with other miners to submit matching fake data. Spot checks and evidence checks exist for this.
- **Report bugs** in scoring privately to security@tryoptia.com. Don't exploit them. Valid reports are rewarded at the owner's discretion.

## 6. Changes

This policy can change. Changes are announced in [`../UPCOMING.md`](../UPCOMING.md) before they apply.
