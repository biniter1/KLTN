"""Client chung để harness tự gọi (chỉ dùng cho lưu lượng "lạc" A7). Spec dạng dict:

    {"protocol": "HTTP", "url": "http://x:8080/api/v1"}
    {"protocol": "GRPC", "service": "cartservice", "addr": "cartservice:7070"}
    {"protocol": "TCP", "kind": "redis", "url": "redis://redis-store:6379/0"}
    {"protocol": "TCP", "kind": "postgres", "dsn": "postgresql://app@postgres-store:5432/app"}

Mỗi lần gọi mở kết nối MỚI (không pool) để metric TCP/HTTP phản ánh đúng số lần gọi.
"""

from __future__ import annotations

# request tối thiểu hợp lệ cho 1 method nghiệp vụ (ưu tiên chỉ đọc) của từng service OB
GRPC_CALLS = {
    "cartservice": ("CartServiceStub", "GetCart", "GetCartRequest", {"user_id": "synth"}),
    "productcatalogservice": ("ProductCatalogServiceStub", "ListProducts", "Empty", {}),
    "currencyservice": ("CurrencyServiceStub", "GetSupportedCurrencies", "Empty", {}),
    "paymentservice": ("PaymentServiceStub", "Charge", "ChargeRequest", None),
    "shippingservice": ("ShippingServiceStub", "GetQuote", "GetQuoteRequest", None),
    "emailservice": ("EmailServiceStub", "SendOrderConfirmation", "SendOrderConfirmationRequest", None),
    "recommendationservice": ("RecommendationServiceStub", "ListRecommendations", "ListRecommendationsRequest",
                              {"user_id": "synth", "product_ids": ["OLJCESPC7Z"]}),
    "adservice": ("AdServiceStub", "GetAds", "AdRequest", {"context_keys": ["kitchen"]}),
}


def grpc_request(service: str):
    import demo_pb2

    _, _, req_name, fields = GRPC_CALLS[service]
    if fields is not None:
        return getattr(demo_pb2, req_name)(**fields)
    address = demo_pb2.Address(street_address="1600 Amphitheatre Parkway", city="Mountain View", state="CA",
                               country="United States", zip_code=94043)
    card = demo_pb2.CreditCardInfo(credit_card_number="4432-8015-6152-0454", credit_card_cvv=672,
                                   credit_card_expiration_year=2039, credit_card_expiration_month=1)
    if service == "paymentservice":
        return demo_pb2.ChargeRequest(amount=demo_pb2.Money(currency_code="USD", units=1), credit_card=card)
    if service == "shippingservice":
        return demo_pb2.GetQuoteRequest(address=address, items=[demo_pb2.CartItem(product_id="OLJCESPC7Z", quantity=1)])
    return demo_pb2.SendOrderConfirmationRequest(email="synth@example.com",
                                                 order=demo_pb2.OrderResult(order_id="synth"))


def call_spec(spec: dict) -> None:
    proto = spec["protocol"]
    if proto == "HTTP":
        import requests

        requests.get(spec["url"], timeout=5).raise_for_status()
    elif proto == "GRPC":
        import grpc
        import demo_pb2_grpc

        stub_name, method, _, _ = GRPC_CALLS[spec["service"]]
        with grpc.insecure_channel(spec["addr"]) as channel:
            getattr(getattr(demo_pb2_grpc, stub_name)(channel), method)(grpc_request(spec["service"]), timeout=5)
    elif spec.get("kind") == "redis":
        import redis

        client = redis.Redis.from_url(spec["url"], socket_timeout=5)
        try:
            client.ping()
        finally:
            client.close()
    else:
        import psycopg

        with psycopg.connect(spec["dsn"], connect_timeout=5) as conn:
            conn.execute("SELECT 1")
