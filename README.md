# qwen-proxy

A headless, OpenAI-compatible local proxy to [chat.qwen.ai](https://chat.qwen.ai). Point any OpenAI client at it and talk to Qwen through your own account. It also ships `qwen-proxy-mcp`, an MCP server that lets other agents ask Qwen.

> **Status: under construction.** This repository is being written from scratch. Commands and options may change before the first release, and the full README will follow.

## Disclaimer

**Unofficial project.** qwen-proxy is an independent, community-made tool. It is not affiliated with, endorsed by, or sponsored by Alibaba Group, Alibaba Cloud, or the Qwen team. "Qwen" and related names and logos are trademarks of their respective owners and are used here only to describe what the tool connects to.

**Your account, your responsibility.** qwen-proxy works with your own Qwen account and acts on your behalf. You alone are responsible for following Qwen's Terms of Service and usage policies. Automated or high-volume use can lead to rate limiting, restrictions, or suspension of your account.

**Captchas are solved by you.** When Qwen shows a captcha, qwen-proxy brings the browser window forward and waits for a person to complete it. It never solves, bypasses, or outsources captchas.

**No warranty.** The software is provided "AS IS", without warranty of any kind (see [LICENSE](LICENSE)). The authors accept no liability for any loss or damage arising from its use, including lost or suspended accounts and lost or exposed data.

**Your data.** Prompts, files, and tool results you send through qwen-proxy go to Qwen and are handled under Qwen's own privacy terms. MCP tools run on your machine with your user permissions; review what each server can do and which tools you approve.

**Lawful use only.** Use qwen-proxy for lawful personal, research, or educational purposes. This disclaimer is not legal advice; if you are unsure whether your use is permitted, consult the applicable terms or a qualified professional.

## Credits

Built with [Enma Studio](https://enma.studio/).

## License

MIT, see [LICENSE](LICENSE).
