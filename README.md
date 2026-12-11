# aws-cost-bot

A small AWS Lambda that sends you yesterday's AWS bill every morning on Telegram (and optionally by email), with month-to-date spend, the month-end forecast, the top services and an alert when you are heading over budget.

[![CI](https://github.com/umair935/aws-cost-bot/actions/workflows/ci.yml/badge.svg)](https://github.com/umair935/aws-cost-bot/actions/workflows/ci.yml)
![AWS Lambda](https://img.shields.io/badge/AWS%20Lambda-FF9900?style=flat&logo=awslambda&logoColor=white)
![AWS SAM](https://img.shields.io/badge/AWS%20SAM-232F3E?style=flat&logo=amazonwebservices&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.13-3776AB?style=flat&logo=python&logoColor=white)
![Telegram](https://img.shields.io/badge/Telegram-26A5E4?style=flat&logo=telegram&logoColor=white)

Built for students and small teams on the free tier, where a forgotten NAT gateway or EC2 instance can quietly run up a bill.

<p align="center"><img src="docs/images/poster.jpg" alt="aws-cost-bot overview" width="460"></p>

## Screenshots

<p>
  <img src="docs/images/01-a-small-lambda-deployed-with-sam.jpg" alt="A small Lambda, deployed with SAM" width="49%">
  <img src="docs/images/02-tested-without-touching-aws.jpg" alt="Tested without touching AWS" width="49%">
</p>

## Example message

```
AWS cost for Wed 02 Dec 2026
Yesterday: $1.53 (up 53% from the day before)
Month to date: $20.50 of $30.00 budget (68%)
Forecast for December: $45.50

Top services yesterday:
  EC2: $1.20
  S3: $0.30
  Cost Explorer: $0.03

ALERT: Forecast $45.50 will go over the monthly budget of $30.00.
```

## How it works

```
EventBridge Scheduler (daily)
        |
        v
   Lambda (Python 3.13, arm64)
        |-- Cost Explorer: yesterday by service, the day before, month to date, forecast
        |-- SSM Parameter Store: Telegram bot token (SecureString)
        |-- Telegram Bot API  -> your chat
        '-- Amazon SES (optional) -> your inbox
```

- Report logic (`src/cost_bot/report.py`) is pure Python and fully unit tested; AWS clients are injected, so the tests run without boto3 or credentials.
- On the 1st of the month the report covers the whole previous month and skips the forecast.
- New accounts without enough history get the report without a forecast instead of an error.
- The bot token never sits in an environment variable or the template; it is read from SSM at run time and the function can only read that one parameter.

## Cost of running it

Lambda, EventBridge Scheduler and SSM standard parameters stay inside the free tier. The Cost Explorer API is not free: each request costs $0.01, and the bot makes four a day, which is about $1.20 a month. The report shows the Cost Explorer line so you can see it.

## Deploy

Requirements: AWS CLI and [AWS SAM CLI](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/install-sam-cli.html), and Cost Explorer enabled once in the Billing console.

1. Create a Telegram bot with [@BotFather](https://t.me/BotFather) and copy the token. Send your bot any message, then open `https://api.telegram.org/bot<token>/getUpdates` to find your chat ID.
2. Store the token:

   ```bash
   aws ssm put-parameter --name /cost-bot/telegram-token --type SecureString --value '<token>'
   ```

3. Deploy:

   ```bash
   sam build
   sam deploy --guided --parameter-overrides TelegramChatId=<chat-id> MonthlyBudgetUsd=30 DailyAlertUsd=2
   ```

4. Trigger it once to check:

   ```bash
   aws lambda invoke --function-name <FunctionName output> out.json && cat out.json
   ```

## Configuration

| Parameter | Default | Meaning |
|---|---|---|
| `TelegramChatId` | empty | Chat to send to; empty skips Telegram |
| `TelegramTokenParameter` | `/cost-bot/telegram-token` | SSM SecureString holding the bot token |
| `EmailFrom`, `EmailTo` | empty | SES-verified addresses; both needed for email |
| `MonthlyBudgetUsd` | empty | Alert when month-to-date or forecast passes this |
| `DailyAlertUsd` | empty | Alert when one day's spend passes this |
| `Schedule` | `cron(0 4 * * ? *)` | UTC schedule; the default is 09:00 in Pakistan |

## Try it locally

With AWS credentials in your shell:

```bash
cd src
python -m cost_bot          # prints the report, sends nothing
python -m cost_bot --send   # uses the same environment variables as the Lambda
```

## Tests

```bash
python -m unittest discover -s tests -v
```

CI runs the tests, lints the template with cfn-lint and runs `sam build`.

## License

MIT
