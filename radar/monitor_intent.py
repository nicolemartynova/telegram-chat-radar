"""Conservative, explainable routing of realtor matches; collection is unchanged."""
import re
import unicodedata

def explicit_buyer_request(text):
    t=unicodedata.normalize('NFKC',text or '').casefold()
    return bool(re.search(r"\b(?:buy|buyer|buyers|buyer['’]s|buyers['’])(?:\s|[-–—:])+requests?\b",t))

def classify(text):
    if explicit_buyer_request(text):return 'buyer_request'
    t=' '.join(unicodedata.normalize('NFKC',text or '').casefold().replace('ё','е').split())
    def has(pattern):return bool(re.search(pattern,t))
    # Seller calls to action are NOT buyer requirements, even with 'seeking/required'.
    seller=has(r"\b(motivated seller|buyers? welcome|offers welcome|available for viewing|for viewings|viewing arrangements|buyer required|buyers required|looking for (?:a |serious |genuine )?buyers?|seeking (?:a |serious |genuine )?buyers?|selling|продаю|продаем|продается|продаются|продам|продажа|продажи|предлагаю|предлагаем|ищу покупателя|нужен покупатель)\b")
    # A request to SEND the asking price is not a quoted seller price.
    quoted_price=has(r"\b(?:owner['’]?s?\s+asking price|asking price\s*[:=–-]?\s*(?:(?:aed|usd|dhs|dirhams)\s*)?\d)")
    if seller or quoted_price:return 'offer'
    property_context=has(r'\b(apartments?|flats?|villas?|townhouses?|penthouses?|studios?|property|properties|bedrooms?|квартир\w*|вилл\w*|таунхаус\w*|пентхаус\w*|студи[яюи]|спаль\w*|спален|недвижимост\w*)\b|\b[1-9]\s*[-/]?\s*(br|bhk|bed|b/r)\b')
    buyer=has(r"\b(looking for|looking to buy|searching for|want to buy|wants to buy|ready to buy|buyer['’]?s?\s*(?:[-:–]\s*)?requests?|requirements?|purchase requirement|ищу|ищем|ищет|куплю|купим|хочет купить|хотят купить|запрос покупателя|запрос клиента|подбираю|подбираем)\b")
    # 'Need' alone also describes sellers needing liquidity; require an object nearby.
    buyer=buyer or has(r'\b(?:need|needs|required|нужен|нужна|нужны|требуется|требуются)\s+(?:(?:a|an|urgent|urgently|срочно|клиенту|для клиента)\s+)?(?:[1-9]\s*[-/]?\s*(?:br|bhk|bed)|apartment|flat|villa|townhouse|studio|квартир|вилл|таунхаус|студи)')
    rental=has(r'\b(for rent|to rent|rental requirement|rent requirement|tenant|аренда|аренду|аренды|сниму|снять)\b')
    # 'Looking for ... for sale' is a valid purchase request; an ad without buyer intent is not.
    if buyer and property_context and not rental:return 'buyer_request'
    if has(r'\b(for sale|distress sale|distress deal|below op|below market|selling under cost)\b'):return 'offer'
    return 'other'
