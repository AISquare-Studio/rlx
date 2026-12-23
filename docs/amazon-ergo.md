# Amazon Ergo

An Amazon Ergo account is a Claude Code account whose model is Amazon Ergo
(`amazon.ergo-1.0`), served by Amazon Bedrock and billed to your AWS account per token. Its
agents work in the fleet like any other.

Bedrock has no Anthropic Messages API for Ergo, so Claude Code does not talk to Bedrock
directly. rlx runs a small bridge of its own for each Ergo account, on `127.0.0.1`, that
translates each request to Bedrock's Converse API. The bridge starts when you add the account
and whenever an agent starts on it. It stops by itself once no Claude Code session of the
account runs and it has been idle for 30 minutes. The bridge process, which reads your key, loads
rlx's own code, Python's standard library and one third-party package, truststore, which checks
Bedrock's certificate against your system's (certifi stands in where truststore cannot load).

## Adding the account

You need an Amazon Bedrock API key. Make a long-term one in the Bedrock console (API keys) in the
AWS Region you will call. A key works only in the Region it was made in. AWS advises long-term
keys for exploration only: give the key an expiry, and its IAM user only what rlx needs,
`bedrock:InvokeModel`, `bedrock:InvokeModelWithResponseStream` and `bedrock:CallWithBearerToken`.

```sh
rlx accounts add --ergo                                   # asks for the key (input hidden)
rlx accounts add --ergo --region eu-central-1             # the Region the key was made in
rlx accounts add --ergo --model us                        # keep requests in US Regions
rlx accounts enable <slot>                                # let rlx pick it automatically too
```

In the app, choose **Amazon Ergo** from the ▾ beside the add button on the Accounts page. The
box asks for the key, the Region (default `us-west-2`) and the inference profile (`--model` on
the command line):

- **global** (the default) is served from any commercial Region, and is the cheaper one.
- **us** keeps requests in US Regions (`us-east-1`, `us-east-2`, `us-west-1`, `us-west-2`) and
  costs 10% more.

The key is checked with Bedrock first, with one tiny streamed request (a fraction of a cent).
Only a key Bedrock takes makes an account. If Bedrock refuses it, rlx shows AWS's own error and
what it means:

| Bedrock says | What it means |
| --- | --- |
| `UnrecognizedClientException` | The key is wrong, expired or revoked. |
| "Credential should be scoped to a valid region" | The key was made in another Region. Name that one with `--region`. |
| `AccessDeniedException` | The key's IAM user may not call Ergo: it needs `bedrock:InvokeModel`, `bedrock:InvokeModelWithResponseStream` and `bedrock:CallWithBearerToken`. Or the model is not enabled for the account. |
| `ResourceNotFoundException` | The profile is not served in that Region. |
| `ThrottlingException` | The key is fine; the per-minute quota is spent right now. The account is added. |

A short-term key (one that starts `bedrock-api-key-`) is taken, with a warning: it stops working
within 12 hours.

Adding again replaces the key of the Ergo account you have, in place. With more than one, name
it with `--slot`, or add another with `--new`. A row's **Replace key** does the same in the app.

rlx keeps the key in a file only you can read, and only the bridge uses it. Claude Code's file
tools are told to leave it alone, on this account and on every other Claude Code account rlx knows,
your plain `claude` included: rlx adds that rule to each one's `settings.json` when you add the
account and whenever it launches Claude Code, and takes it out when you remove the account. An
account whose `settings.json` is a link to a file of your own is left as it is: copy the three
rules that name `ergo-bedrock.key` and `bedrock-bridge` there yourself, from the `deny` list in
`~/.claude/settings.json`. Launches on that account say so until you do.

## What the account runs

Every model a launch names (`opus`, `sonnet`, a full id) runs as Ergo's inference profile: Ergo
is the only model the account has. A model of another provider (a Kimi or GPT id) is refused
before anything starts. `--effort` takes `low`, `medium`, `high`, `xhigh` or `max`, the same five
as Claude Code. The account starts at `medium`: with no effort named, Claude Code asks for
`high` on every turn, so rlx writes `"effortLevel": "medium"` into the account's settings
when they name none, and keeps one already there. Nothing is pinned, so `/effort` in a
session and `--effort` at a launch still change it.

The account's settings tell Claude Code a context window of 1,000,000 tokens and an output limit
of 32,000. Claude Code's web search is denied.

## Usage, limits and cost

Bedrock has no plan windows to read. The Accounts page and `rlx accounts usage` show what the
account spent instead, as `$0.42 today` and `$3.10 this month`. These figures are an
estimate: the account's own transcripts priced at the list price ($1.00 in / $3.00 out per
million tokens on the global profile, 10% more on the US one; cache reads $0.03, cache writes
$1.25). Every request is priced at the profile it ran on, even one Claude Code asked for under
another model's name: the bridge runs the account's profile whatever was asked. Your AWS bill
is the real figure.

A `ThrottlingException` means the per-minute token quota for Ergo is spent. Claude Code retries
it, and rlx treats the account as limited for one minute.

## What stands aside

As on a Kimi account: Remote Control, explainability tracing and auto mode stand aside (its
agents run in `acceptEdits`), and no direct call to the Anthropic API is made from its
environment. An agent never moves between Ergo and another provider mid-conversation, nor
between two Ergo accounts on different Regions or profiles.

## Doctor

`rlx doctor` has a row for each Ergo account: its key file, and its Region and profile. Once
the account's bridge has started, the bridge has a row of its own: running or stopped, its port,
and the last error Bedrock answered with.

## After an rlx update

A bridge that is running is never replaced while a Claude Code session of its account runs, so an
update's bridge fixes reach an account only after its sessions end: stop its agents, quit any
other Claude Code on it, and the next one rlx starts there gets the new bridge.

If the bridge stops answering while sessions run, the same steps bring it back: end the account's
sessions, then start again.

## Removing it

`rlx accounts remove <slot>` stops the account's bridge and deletes its key file. While agents or
other Claude Code sessions run on the account it is refused, as their next request would fail: end
them first, or add `--force`. The key itself stays valid in the Bedrock console until you revoke it
there.
