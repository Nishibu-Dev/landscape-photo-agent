# 撮影結果の報告を、LLM の判断に任せず必ず RecordAgent に渡す
#
# 予測の直後に「今日の美ヶ原は霧氷ありでした」と報告すると、直前の会話に引きずられた LLM が
# 予測を答えてしまい、記録されないことがあった。報告とはっきり分かる文はここで判別し、
# LLM を呼ばずに引き渡す。はっきりしない文は、これまでどおり LLM が振り分ける。

import re
import unicodedata

from google.adk.models import LlmResponse
from google.genai import types

from tools.logger import get_logger

logger = get_logger(__name__)

_PHENOMENON = r"(?:霧氷|樹氷|放射霧|霧|凝華|ダイヤモンドダスト|雲海|光芒|光|朝焼け)"
_RESULT = (
    r"(?:あり|有り|なし|無し|なかった|無かった|バッチリ|ばっちり|ダメ|だめ"
    r"|出た|出て(?:た|い)|出ました|出なかった|出ません"
    r"|[付つ]いた|[付つ]いて(?:た|い)|[付つ]きました|[付つ]かなかった|[付つ]きません"
    r"|見れた|見れました|見えた|見えました|撮れた|撮れました|撮れなかった)"
)
_REPORT = re.compile(
    rf"{_PHENOMENON}\s*(?:は|が|も|、|,|:)?\s*(?:少し|すこし|うっすら|全く|まったく)?\s*{_RESULT}(?!そう)"
)
# 質問・予測・分析・ノウハウ・条件の話が混ざる文は、報告と決めつけない
_NOT_REPORT = re.compile(
    r"\?|ですか|ますか|でしょうか|かな(?!かった)|教えて|知りたい|どう|なぜ|なんで|いつ"
    r"|明日|明後日|あさって|今夜|(?:予測|予報|予想)(?!どおり|通り|より|は外れ|が外れ|に反して|では)|確率|そう[?。]?$"
    r"|分析|傾向|比較|比べ|条件|ルール|ロジック|基準|提案|ノウハウ|知見|覚えて"
    r"|[日夜朝時](?:は|と|の|に|を|が)[^。]*(?:多い|少ない|違い)|なら|たら|場合|とき|時は"
)


def is_result_report(text: str) -> bool:
    """撮影結果の報告だとはっきり分かる文か。"""
    text = unicodedata.normalize("NFKC", text or "").strip()
    return bool(_REPORT.search(text)) and not _NOT_REPORT.search(text)


def route_report_to_record(callback_context, llm_request) -> LlmResponse | None:
    """before_model_callback。報告なら RecordAgent への引き渡しを返し、それ以外は None(通常どおり)。"""
    content = callback_context.user_content
    text = "".join(p.text or "" for p in (content.parts or [])) if content else ""
    if not is_result_report(text):
        return None
    # RecordAgent から戻された場合に、渡し合いを繰り返さない
    if callback_context.state.get("report_routed") == callback_context.invocation_id:
        return None
    callback_context.state["report_routed"] = callback_context.invocation_id
    logger.info("route_report_to_record: 結果報告として RecordAgent に渡す")
    return LlmResponse(content=types.Content(role="model", parts=[types.Part(
        function_call=types.FunctionCall(name="transfer_to_agent", args={"agent_name": "RecordAgent"}),
        # LLM が作った呼び出しではないため署名が無い。Gemini 3 系の署名の検証を省く指定
        thought_signature=b"skip_thought_signature_validator",
    )]))
