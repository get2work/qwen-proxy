"""WAF artefacts for the plain-HTTP transport (spec §2.3).

The Aliyun WAF in front of chat.qwen.ai wants a signed browser fingerprint on
every ``/api/v2/*`` call. In browser mode Qwen's own page produces it; with
``QWEN_BROWSER=0`` these modules forge it:

* :mod:`.fingerprint` - the 37-field device row everything else is derived from
* :mod:`.ssxmod` - the ``ssxmod_itna``/``ssxmod_itna2`` cookies
* :mod:`.bxua` - the ``bx-ua`` header (a fresh one per request)
* :mod:`.midtoken` - the ``bx-umidtoken`` header, fetched and cached

Import from the submodules. The package re-exports nothing: a ``fingerprint``
function here would shadow the ``fingerprint`` submodule, so
``import qwen_proxy.waf.fingerprint as m`` would bind the function.

Whether the forged path still satisfies the live WAF is unverified (spec §2.3).
"""
