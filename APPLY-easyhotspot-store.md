# EasyHotSpot modules, subscriptions and approved updates — applying it

This adds to the EasyHotSpot fleet (APPLY-easyhotspot-fleet.md):

* **Platform › EasyHotSpot boxes › Modules & prices** — every module of the EasyHotSpot box (they arrive by themselves
  from the boxes' check-ins) as *included*, *paid* or *not offered*; on by default or not; monthly / yearly price,
  other countries' prices, free trial days, grace days; unpaid = *locked* or *works on the box, the TapTap relay only
  when paid*. Two terminal levels are sold the same way: **Linux tools** and the **Root shell**.
* **Subscriptions** — box owners' orders. Wave orders confirm themselves (Wave's signed webhook checks the amount);
  QMoney / Afrimoney / cash / bank orders wait for staff with the transaction id the owner gave (every support agent
  with an email is told).
* **Releases** — every EasyHotSpot commit waits for approval. Approve it for **test boxes**, then **early** boxes, then
  **every box**; call it a hotfix, security fix, update, patch or other, with words for box owners. When installs fail
  on several boxes the rollout **pauses by itself** and the support team gets an email. **Recall** stops a release and
  warns the boxes that have it.
* On a box's page: its modules (give one free, block one, give days), its orders, and whether it is a **test box**.
* The relay (`/api/appliance/v1/link-relay/alloc`) refuses a box whose phone-app or Boxes-together module is unpaid.

## 1. Code and database

```
git apply taptap-easyhotspot-store.patch      # or copy the files of the zip into place
python manage.py migrate core                  # 0157_ehs_store
```

Nothing changes for any box until you decide: modules arrive as *included*.

## 2. The first releases

The fleet already reads EasyHotSpot's commits from GitHub every 5 minutes. **The very first time**, the newest commit is
approved for every box (so nobody is stuck); every later commit waits on *Releases*. Mark one or two of your own boxes
as **test boxes** on their pages.

Deploy this TapTap update **before** pushing the EasyHotSpot box update that asks for approval: a box with the new code
asks TapTap what it may install, and waits when TapTap does not say.

## 3. Wave (optional)

Nothing new to set: module orders use TapTap's Wave account (Platform › Wave) and its webhook
(`/api/online-buy/webhook/wave/`, references starting with `EHSM-`). Wave is offered for prices in TapTap's Wave
currency; elsewhere owners pay by hand. Payers come back to `/ehs/order/<ref>/`.

## 4. Selling a module

Platform › EasyHotSpot boxes › Modules & prices → open a module → *Paid*, a monthly and/or yearly price, maybe a few
free trial days → Save. Boxes that already used it keep it free for 30 days (change *free for earlier users until*).
Boxes see it within 10 minutes.

## Tests

```
python manage.py test core.tests.test_ehs_store core.tests.test_ehs_fleet
```
