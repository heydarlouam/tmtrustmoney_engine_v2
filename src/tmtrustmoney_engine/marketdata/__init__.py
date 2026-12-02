"""Market data: the live price feed client.

Market data enters the system only through the existing Cloudflare Price Feed
Worker. This package consumes that stream; it never invents, replays or
simulates prices.
"""
