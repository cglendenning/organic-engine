"""Half-price Claude requests with a hard monthly spending cap.

The most a request could cost is set aside before it is sent, so a crash can never hide spending.
"""

import json

MODEL = "claude-opus-5-6"
# US dollars per million tokens at the batch rate, half of $4 in and $20 out.
INPUT_RATE, OUTPUT_RATE = 2.0, 10.0
MONTHLY_CAP = 15.0


class OverBudget(Exception):
    pass


def cost(input_tokens, output_tokens):
    return (input_tokens * INPUT_RATE + output_tokens * OUTPUT_RATE) / 1_000_000


def month_budget(budget, now):
    month = now.strftime("%Y-%m")
    return budget if budget and budget["month"] == month else {"month": month, "spent": 0.0}


def request(custom_id, system, content, schema, max_tokens, effort):
    return {"custom_id": custom_id, "params": {
        "model": MODEL,
        "max_tokens": max_tokens,
        "system": system,
        "messages": [{"role": "user", "content": content}],
        "output_config": {"effort": effort, "format": {"type": "json_schema", "schema": schema}},
    }}


class Claude:
    def __init__(self, client=None):
        if client is None:
            import anthropic
            client = anthropic.Anthropic()
        self.client = client

    def worst_case(self, requests):
        total = 0.0
        for item in requests:
            params = item["params"]
            counted = self.client.messages.count_tokens(
                model=params["model"], system=params["system"], messages=params["messages"],
                output_config=params["output_config"])
            total += cost(counted.input_tokens, params["max_tokens"])
        return total

    def reserve(self, requests, budget):
        """Set aside the most these requests could cost. Save `budget` before sending them."""
        amount = self.worst_case(requests)
        if budget["spent"] + amount > MONTHLY_CAP:
            raise OverBudget(
                f"This could cost ${amount:.2f} and ${budget['spent']:.2f} of the ${MONTHLY_CAP:.0f} monthly cap is used.")
        budget["spent"] += amount
        return amount

    def send(self, requests):
        return self.client.messages.batches.create(requests=requests).id

    def ended(self, pending):
        return self.client.messages.batches.retrieve(pending["batch"]).processing_status == "ended"

    def collect(self, pending, budget):
        """Answers by request id. A request that failed maps to its reason as an Exception."""
        answers, spent = {}, 0.0
        for item in self.client.messages.batches.results(pending["batch"]):
            if item.result.type != "succeeded":
                answers[item.custom_id] = RuntimeError(f"Claude request {item.result.type}")
                continue
            message = item.result.message
            spent += cost(message.usage.input_tokens, message.usage.output_tokens)
            answers[item.custom_id] = _answer(message)
        if budget["month"] == pending["month"]:
            budget["spent"] += spent - pending["reserved"]
        return answers, spent


def _answer(message):
    if message.stop_reason != "end_turn":
        return RuntimeError(f"Claude stopped early: {message.stop_reason}")
    try:
        return json.loads(next(b.text for b in reversed(message.content) if b.type == "text"))
    except (StopIteration, ValueError) as error:
        return RuntimeError(f"Claude's answer was not readable: {error!r}")
