# Twiggy Genie

Genie helps a customer choose dishes and review a food delivery before placing an order.

## Language

**Dietary restriction**:
A customer's diet or declared allergen that rules out a dish, even when the customer requests it by name.
_Do not call it_: Preference

**Order exclusion**:
An allergen the customer asks to avoid for this particular **Order**, even if it is not saved as a **Dietary restriction**. It applies until the **Order** is placed.
_Do not call it_: Dietary restriction

**Cart**:
The dishes and quantities a customer is currently considering.
_Do not call it_: Pending order

**Order preview**:
A summary of the dishes, quantities, total and destination the customer is being asked to approve. A change to any of these details makes the preview stale.
_Do not call it_: Order confirmation

**Stale preview**:
An **Order preview** that no longer describes the current proposed delivery. The customer must review a new preview before placing an **Order**.
_Do not call it_: Expired preview

**Customer approval**:
The customer's explicit agreement to place the order shown in the **Order preview**. A request to edit the **Cart** does not count as approval.
_Do not call it_: Preview

**Default budget** (UI: **Saved budget**):
The customer's usual spending limit for a whole **Cart**, saved on their profile. Exceeding it requires a **One-time override** (customer permission).
_Do not call it_: Per-dish limit

**One-time override** (API: `approved_budget`):
The customer's permission to raise the **Default budget** for this particular **Order** only.
_Do not call it_: Order limit

**Order limit** (UI: **Hard cap**):
A strict maximum spending cap the customer sets for this particular **Order**. It applies until the customer changes it. When both a budget and a **Hard cap** are set, the lower amount applies.
_Do not call it_: Default budget

**High-value order**:
An **Order** with a total above ₹2,000. It requires an extra **Customer approval** even if the customer already agreed to raise the **Default budget**.
_Do not call it_: Over-budget order

**Order**:
A delivery request that Twiggy has placed for a customer.
_Do not call it_: Cart

**Chat session** (UI: an item in **Chat history**):
One complete, switchable conversation thread with Genie (from the customer's first message through all follow-up turns), just like a conversation in ChatGPT, Claude, or Gemini. Starting a new **Chat session** (`+`) saves the previous one instead of erasing it.
_Do not call it_: Single prompt, Auth session

**Chat history**:
The list of a customer's saved **Chat sessions**, ordered most recent first. Clicking an item loads that full conversation thread; it never lists individual messages as separate entries.
_Do not call it_: Prompt list, Order history
