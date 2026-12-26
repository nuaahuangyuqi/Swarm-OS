# /// script
# requires-python = ">=3.12"
# dependencies = ["fastapi==0.168.4", "uvicorn==0.58.0", "websockets==15.0.1", "pydantic==2.14.4"]
# ///
"""使用 packages 中的本地源码。uv run --python 3.12 run_m4.py [smoke|single|baseline|faults|stability|all|e12|e20|e21|order|batch4|batch3|e14|e15|e16|e17|e22]"""
import asyncio

if __name__ == "__main__":
    from experiment.run import main
    asyncio.run(main())
