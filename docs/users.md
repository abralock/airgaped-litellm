# Using the LLM gateway

The gateway gives you one OpenAI-compatible address for Claude models, with your own API
key. Your admin sends you an invite link to get started.

## Get a key

1. Open the invite link and set a password. Afterwards, log in at `https://<gateway>/ui`.
2. **Virtual Keys → + Create New Key**: give it a name, pick the models, create it.
3. Copy the key (`sk-...`) right away. It's shown only once.

Limits:

- Each key expires after at most **30 days**. Create a new one when that happens.
- You may spend **$500 a week** across all your keys, or more if your team allows it.
  It resets every Monday 00:00 Taiwan time. When you reach it, calls fail with
  `ExceededBudget ... over budget` until then; ask your admin if you need more.
- Every call is recorded against your key and your name, and admins can see who spent what.

Your key is personal: don't share it, and don't put it in shared code or config. Its
spend is recorded under your name, and the gateway tells the admins when a key, or your
keys together, are used from several computers. If a teammate needs access, ask your admin to invite them.

Delete a key in the UI as soon as you stop using it, or if it may have leaked.
Keep to the keys you need: admins are told about anyone holding more than 5 keys that
haven't expired.

## Models

| Model | Goes to |
| --- | --- |
| `bedrock/claude-sonnet` | Claude Sonnet on AWS Bedrock. Falls back to `corp/claude-sonnet` if Bedrock fails |
| `bedrock/claude-haiku` | Claude Haiku on AWS Bedrock (faster, cheaper). Falls back to `corp/claude-haiku` |
| `bedrock/deepseek` | DeepSeek V3.2 on AWS Bedrock: the cheapest, about a third of Claude Haiku's price. No fallback |
| `corp/claude-sonnet` | Claude Sonnet through the corporate LiteLLM |
| `corp/claude-haiku` | Claude Haiku through the corporate LiteLLM |

`GET https://<gateway>/v1/models` with your key lists what you can use.

## Call a model

curl:

```sh
curl https://<gateway>/v1/chat/completions \
  -H "Authorization: Bearer $LITELLM_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model": "bedrock/claude-sonnet", "messages": [{"role": "user", "content": "Hello"}]}'
```

OpenAI Python SDK:

```python
from openai import OpenAI

client = OpenAI(base_url="https://<gateway>/v1", api_key="sk-...")
reply = client.chat.completions.create(
    model="bedrock/claude-sonnet",
    messages=[{"role": "user", "content": "Hello"}],
)
print(reply.choices[0].message.content)
```

Any tool that accepts an OpenAI-compatible base URL and API key works the same way. Use
`https://<gateway>/v1` as the base URL.

If your tool rejects the gateway's certificate, ask your admin for the company CA bundle
and point the tool at it (`SSL_CERT_FILE` for Python).

## See your usage

The UI's **Usage** page shows your spend per key and model. Your spend this week and your
weekly limit are on your user page.
