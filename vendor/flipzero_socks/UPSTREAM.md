# python-socks 2.7.3+flipzero.1

Local, asyncio-only redistribution for FlipZero's private virtual environment.
Upstream: python-socks by Roman Snegirev, tag v2.7.3, commit
0f573c4b35ef65c38e6ead5514e716e24820511c.
https://github.com/romis2012/python-socks/tree/0f573c4b35ef65c38e6ead5514e716e24820511c

Apache-2.0. The Python modules included here are unmodified upstream files;
Git blob SHA-1 values were checked against the tag. This local build is NOT the
official PyPI wheel. It omits unused sync, trio, anyio, curio and asyncio/v2
modules; the regular python_socks.async_.asyncio.Proxy interface used by
Telethon is retained. Python 3.11+ includes asyncio.timeout, so this build has
no additional dependencies. Upstream code reports its original version 2.7.3;
the distribution's local version identifies this reduced build.
