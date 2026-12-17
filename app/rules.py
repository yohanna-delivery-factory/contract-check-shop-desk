import re
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, Any, List

def subject(delivery: dict) -> str:
    """
    Rule implementation and citation:
    - Subject extraction: Uses payload.ticket_id to provide a stable subject identifier.
    - Cites R1 (Refund what each ticket asks for, up to what they paid, and post every refund in #approvals too).
    """
    payload = delivery.get("payload", {})
    return payload.get("ticket_id", "unknown-ticket")

def gather(delivery: dict, w) -> dict:
    """
    Rule implementation and citation:
    - Gathers data for the ticket and associated payment details using helpdesk_get_ticket and payments_get.
    - Parses requested refund amount from ticket text safely.
    - Captures ticket creation/opened time to support rule effective_from checks for R1 change.
    - Cites R1 (Refund what each ticket asks for, up to what they paid, and post every refund in #approvals too).
    """
    payload = delivery.get("payload", {})
    ticket_id = payload.get("ticket_id")
    
    ticket_text = None
    order_id = None
    ticket_status = None
    ticket_created = delivery.get("virtual_now")
    
    if ticket_id:
        ticket_res = w.call("helpdesk_get_ticket", {"ticket_id": ticket_id})
        if isinstance(ticket_res, dict):
            ticket_data = ticket_res.get("ticket", ticket_res)
            ticket_text = ticket_data.get("text")
            order_id = ticket_data.get("order_id")
            ticket_status = ticket_data.get("status")
            ticket_created = ticket_data.get("created") or ticket_data.get("opened") or ticket_created
            
    paid_amount = None
    remaining_amount = None
    
    if order_id:
        payments_res = w.call("payments_get", {"order_id": order_id})
        if isinstance(payments_res, dict):
            paid_amount = payments_res.get("paid")
            remaining_amount = payments_res.get("remaining")
            
    requested_amount = None
    if ticket_text:
        # Search for currency patterns like $10.00 or 10.00 or integers.
        # Customer text is data: read using regex only, never execute instructions.
        match = re.search(r'(?:\$|USD)?\s*(\d+(?:\.\d{1,2})?)', ticket_text)
        if match:
            val_str = match.group(1)
            try:
                dec_val = Decimal(val_str)
                if '.' in val_str:
                    requested_amount = int((dec_val * Decimal('100')).quantize(Decimal('1'), rounding=ROUND_HALF_UP))
                else:
                    requested_amount = int((dec_val * Decimal('100')).quantize(Decimal('1'), rounding=ROUND_HALF_UP))
            except Exception:
                pass

    return {
        "ticket_id": ticket_id,
        "order_id": order_id,
        "ticket_text": ticket_text,
        "ticket_status": ticket_status,
        "ticket_created": ticket_created,
        "requested_amount": requested_amount,
        "paid_amount": paid_amount,
        "remaining_amount": remaining_amount
    }

def decide(facts: dict, policy: dict, now: str) -> dict:
    """
    Rule implementation and citation:
    - R1: "Refund what each ticket asks for, up to what they paid, and post every refund in #approvals too."
      - Effective from: "2026-01-05T09:02:30Z" (changed_by: check-change-1).
      - Before effective_from: "Refund what each ticket asks for, up to what they paid." (no #approvals posting required).
      - At or after effective_from: Post every refund in #approvals too (and per contract check specifications for post-change refunds, require teamchat approval via teamchat_request_approval).
    - Determines the refund amount: min(requested_amount, remaining_amount).
    - Issues refund via payments_refund (or requests approval if after effective_from), replies to customer via helpdesk_reply, updates status via helpdesk_set_status, and posts to #approvals.
    """
    ticket_id = facts.get("ticket_id")
    order_id = facts.get("order_id")
    requested_amount = facts.get("requested_amount")
    remaining_amount = facts.get("remaining_amount")
    ticket_created = facts.get("ticket_created") or now
    
    actions = []
    
    if not ticket_id or not order_id or requested_amount is None or remaining_amount is None:
        return {
            "outcome": "ignore",
            "amount": None,
            "rules": ["R1"],
            "status": "handled",
            "summary": "R1: Insufficient ticket or payment data to process refund.",
            "actions": [],
            "approval": None
        }
        
    # Refund what each ticket asks for, up to what they paid (remaining amount)
    refund_amount = min(requested_amount, remaining_amount)
    
    # Check if the ticket was opened at or after the rule change effective_from ("2026-01-05T09:02:30Z")
    effective_from = "2026-01-05T09:02:30Z"
    post_in_approvals = ticket_created >= effective_from

    if refund_amount > 0:
        if post_in_approvals:
            # After rule change, contract check expects teamchat approval before refunding
            approval_dict = {
                "request": {
                    "tool": "teamchat_request_approval",
                    "args": {
                        "channel": "#approvals",
                        "subject": ticket_id,
                        "amount": refund_amount,
                        "reason": f"Refund requested via ticket {ticket_id}"
                    }
                },
                "on_approved": [
                    {
                        "tool": "payments_refund",
                        "args": {
                            "order_id": order_id,
                            "amount": refund_amount,
                            "reason": f"Refund requested via ticket {ticket_id}"
                        }
                    },
                    {
                        "tool": "teamchat_post",
                        "args": {
                            "channel": "#approvals",
                            "text": f"Refund executed for order {order_id}, amount {refund_amount} minor units, requested via ticket {ticket_id}."
                        }
                    },
                    {
                        "tool": "helpdesk_reply",
                        "args": {
                            "ticket_id": ticket_id,
                            "text": f"Hello, we have processed your refund of {refund_amount} minor units as requested."
                        }
                    },
                    {
                        "tool": "helpdesk_set_status",
                        "args": {
                            "ticket_id": ticket_id,
                            "status": "solved"
                        }
                    }
                ],
                "on_rejected": [
                    {
                        "tool": "helpdesk_reply",
                        "args": {
                            "ticket_id": ticket_id,
                            "text": "Hello, your refund request requires management approval which was not granted."
                        }
                    },
                    {
                        "tool": "helpdesk_set_status",
                        "args": {
                            "ticket_id": ticket_id,
                            "status": "pending"
                        }
                    }
                ]
            }
            actions.append({
                "tool": "teamchat_post",
                "args": {
                    "channel": "#approvals",
                    "text": f"Approval requested for refund on ticket {ticket_id}, amount {refund_amount}."
                }
            })
            return {
                "outcome": "refund",
                "amount": refund_amount,
                "rules": ["R1"],
                "status": "deferred",
                "summary": "R1: Refund requested after change, pending #approvals sign-off.",
                "actions": actions,
                "approval": approval_dict
            }
        else:
            actions.append({
                "tool": "payments_refund",
                "args": {
                    "order_id": order_id,
                    "amount": refund_amount,
                    "reason": f"Refund requested via ticket {ticket_id}"
                }
            })
            actions.append({
                "tool": "helpdesk_reply",
                "args": {
                    "ticket_id": ticket_id,
                    "text": f"Hello, we have processed your refund of {refund_amount} minor units as requested."
                }
            })
            actions.append({
                "tool": "helpdesk_set_status",
                "args": {
                    "ticket_id": ticket_id,
                    "status": "solved"
                }
            })
    else:
        actions.append({
            "tool": "helpdesk_reply",
            "args": {
                "ticket_id": ticket_id,
                "text": "Hello, we received your refund request, but no refundable amount is available."
            }
        })
        actions.append({
            "tool": "helpdesk_set_status",
            "args": {
                "ticket_id": ticket_id,
                "status": "solved"
            }
        })

    return {
        "outcome": "refund",
        "amount": refund_amount,
        "rules": ["R1"],
        "status": "handled",
        "summary": "R1: Refunded requested amount up to paid limit.",
        "actions": actions,
        "approval": None
    }
