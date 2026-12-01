import copy

CLIENT_INFO = {
    "clientId": "client1",
    "name": "Тест",
    "webHookUrl": "",
    "permissions": "psfj",
    "accounts": [
        {"id": "acc_black", "sendId": "s1", "balance": 1_500_000, "creditLimit": 1_000_000,
         "type": "black", "currencyCode": 980, "cashbackType": "UAH",
         "maskedPan": ["537541******1234"], "iban": "UA1"},
        {"id": "acc_usd", "sendId": "s2", "balance": 10_000, "creditLimit": 0,
         "type": "white", "currencyCode": 840, "cashbackType": "None",
         "maskedPan": ["444111******9999"], "iban": "UA2"},
    ],
    "jars": [
        {"id": "jar1", "sendId": "j1", "title": "Відпустка", "description": "",
         "currencyCode": 980, "balance": 200_000, "goal": 3_000_000},
    ],
}


def client_info(**over) -> dict:
    data = copy.deepcopy(CLIENT_INFO)
    data.update(over)
    return data


def make_item(**over) -> dict:
    item = {
        "id": "tx1", "time": 1_760_000_000, "description": "Сільпо", "mcc": 5411,
        "originalMcc": 5411, "hold": False, "amount": -25_000, "operationAmount": -25_000,
        "currencyCode": 980, "commissionRate": 0, "cashbackAmount": 250, "balance": 1_000_000,
    }
    item.update(over)
    return item
