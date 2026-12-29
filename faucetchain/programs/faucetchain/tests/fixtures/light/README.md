# ZK Compression, as deployed on devnet

Copies of public accounts read from devnet on 28 December 2026, so the
compressed withdrawal is tested against the real programs without a network.
The programs are Light Protocol's (Apache-2.0,
https://github.com/Lightprotocol/light-protocol), unmodified. `noop.so` is the
SPL noop program.

| File | Account | Deployed at slot | SHA-256 |
|---|---|---|---|
| `light_system.so` | `SySTEM1eSU2p4BGQfQpimFEWWSC1XDFeun3Nqzz3rT7` | 534267730 | `1b9ebc5a93ffea16912ce876b4fc657cdd160dc503043ce21195373286c9ed29` |
| `account_compression.so` | `compr6CUsB5m2jS4Y3831ztGSTnDpnKJTKS95d64XVq` | 534267617 | `a1b796ab62a0b014f1e1474ddb6de8b1c1f5f1f31501c223ec07ab8e93156d56` |
| `compressed_token.so` | `cTokenmWW8bLPjZEBAUgYy3zKxQZW6VKi7bqNFEVv3m` | 534267789 | `213f800a030fad019ae481e6a56089273e2a3b8e6f4aeff3ca778cc8c711a0f5` |
| `noop.so` | `noopb9bkMVfRPU8AsbpTUg8AQkHtKwMYZiFUjNRtMmV` | 163362765 | `45368e195ed653adfc404a027a33bd0357ed50afe6d70e2d1a7f860c10d7c52a` |
| `registered_program.bin` | `35hkDgaAKwMCaxRz2ocSZ6NaUrtKkyNqU6c4RV3tYJRh` | | |
| `output_queue.bin` | `oq1na8gojfdUhsfCpyjNt6h4JaDWtHf1yQj4koBWfto` | | |

The programs are upgradable and these copies do not follow them. Read them again
before a deploy, and check that mainnet runs the same code.
