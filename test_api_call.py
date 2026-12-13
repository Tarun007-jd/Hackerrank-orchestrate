import sys
sys.path.insert(0, r'E:\Orchestrate\hackerrank-orchestrate-december26\code')
import asyncio
from llm_client import call_model

async def test():
    # Use gemini-3.5-flash-lite which doesn't need thinking_level
    result = await call_model(
        model='gemini-3.5-flash-lite',
        system_instruction='You are a helpful assistant.',
        contents='What is 2+2?',
        stage='test',
    )
    print('Result:', result)
    print('Prompt tokens:', result['prompt_tokens'])
    print('Completion tokens:', result['completion_tokens'])
    print('Thought tokens:', result['thought_tokens'])

asyncio.run(test())
