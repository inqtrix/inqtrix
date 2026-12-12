"""Load the OpenAI client's resource modules at import, not at the first call.

``AsyncOpenAI`` imports the modules of a resource lazily, at its first use. The
first chat completion or responses call of a process would spend that import
(with openai 3.60 about 7 and 25 ms) on the event loop that every run and
request shares. Each adapter built on the OpenAI client imports this module, so
the cost falls at startup instead. The resource packages only resolve their
names on access, so the modules that hold the resource classes are named here,
each one by itself: the responses resource does not bring the chat completions
along.
"""

import openai.resources.chat.chat  # noqa: F401
import openai.resources.responses.responses  # noqa: F401
