# Twiggy Genie

Genie helps a customer choose dishes and review a food delivery before placing an order.

## Language

**Dietary restriction**:
A customer's diet or declared allergen that rules out a dish, even when the customer requests it by name.
_Avoid_: Preference

**Order exclusion**:
An allergen the customer asks to avoid for this particular **Order**, even if it is not saved as a **Dietary restriction**. It applies until the **Order** is placed.
_Avoid_: Dietary restriction

**Cart**:
The dishes and quantities a customer is currently considering.
_Avoid_: Pending order

**Order preview**:
A summary of the dishes, quantities, total and destination the customer is being asked to approve. A change to any of these details makes the preview stale.
_Avoid_: Order confirmation

**Stale preview**:
An **Order preview** that no longer describes the current proposed delivery. The customer must review a new preview before placing an **Order**.
_Avoid_: Expired preview

**Customer approval**:
The customer's explicit agreement to place the order shown in the **Order preview**. A request to edit the **Cart** does not count as approval.
_Avoid_: Preview

**Default budget**:
The customer's usual spending limit for a whole **Cart**. Exceeding it requires the customer's permission.
_Avoid_: Per-dish limit

**Order limit**:
A spending cap the customer gives for this particular **Order**. It applies until the customer changes it.
_Avoid_: Default budget

**High-value order**:
An **Order** with a total above ₹2,000. It requires an extra **Customer approval** even if the customer already agreed to raise the **Default budget**.
_Avoid_: Over-budget order

**Order**:
A delivery request that Twiggy has placed for a customer.
_Avoid_: Cart
