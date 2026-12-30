# Sample report: Orders API

This compares [version 1](../examples/orders-before.json) and [version 2](../examples/orders-after.json) of a made-up Orders API. To create the full JSON report:

```sh
python -m contractlens examples/orders-before.json examples/orders-after.json
```

**Result: 10 findings (8 high priority, 2 medium priority)**

| ID | Priority | Operation | Finding | Field | Before | After |
|---|---|---|---|---|---|---|
| F001 | High | `POST /orders` | New required request field | `deliverySlot` | productId, quantity | deliverySlot |
| F002 | High | `POST /orders` | Request type changed | `quantity` | number | integer |
| F003 | High | `POST /orders` | Response field removed | `trackingUrl` | declared | not declared |
| F004 | Medium | `POST /orders` | New response values possible | `status` | placed, shipped | placed, shipped, returned |
| F005 | High | `POST /orders` | Response type changed | `total` | number | string |
| F006 | High | `DELETE /orders/{orderId}` | Operation removed | - | declared | not declared |
| F007 | High | `GET /orders/{orderId}` | New required parameter | `region` | optional | required |
| F008 | High | `GET /orders/{orderId}` | Response field removed | `trackingUrl` | declared | not declared |
| F009 | Medium | `GET /orders/{orderId}` | New response values possible | `status` | placed, shipped | placed, shipped, returned |
| F010 | High | `GET /orders/{orderId}` | Response type changed | `total` | number | string |

For a new required field, **Before** lists the fields that were already required.

Changes to `Order` appear twice because two operations return it.

## Evidence for F001

Requests that previously omitted this field may now fail validation.

```json
{
  "before": {
    "pointer": "/components/schemas/NewOrder/required",
    "value": [
      "productId",
      "quantity"
    ]
  },
  "after": {
    "pointer": "/components/schemas/NewOrder/required/2",
    "value": "deliverySlot"
  }
}
```

## What it left out

Version 2 also adds an optional `giftNote` field to the request. It isn't reported, because old clients can keep sending requests without it.
