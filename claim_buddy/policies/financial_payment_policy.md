# Financial Payment Policy for Motor Claims

Policy ID: financial-payment-policy · Version 0.2.0 · Effective 2026-12-16 · Owner: Claims Finance

This policy governs how Claim Buddy pays motor own-damage claims after the Claim Agent hands them to Finance: payment to the panel workshop that repaired the car, or reimbursement to a policyholder who repaired it elsewhere. The Finance Agent applies it, and so does any finance officer who takes a case over. The numbers in this document are also held in `financial_payment_policy.yaml`. The two must always agree, and both carry the same version.

All figures in this version are placeholders for the team to confirm.

## 1. Purpose and scope

1.1 This policy covers payments for claims the Claim Agent has assessed and handed to Finance. Each payment is matched to an invoice and to the approved assessment before money moves.

1.2 Decisions are made by applying the rules below to recorded facts. A language model may write a payment advice, but it never decides whether to pay, how much, or to whom.

## 2. Definitions

2.1 **Payable:** the approved claim assessment the Claim Agent hands to Finance. It records the approved repair lines, the approved repair amount, the excess, the payee and any underwriting conditions.

2.2 **Approved amount:** the repair amount in the payable, including GST.

2.3 **Tolerance:** the amount by which a panel workshop's invoice may exceed the approved amount: 5% of the approved amount or SGD 200, whichever is lower.

2.4 **Payee:** the panel workshop booked for the repair, or the policyholder for a reimbursement.

2.5 **Hold:** a payment that is approved in amount but may not be made until a recorded fact or a named person releases it.

## 3. Handover

3.1 **Recording the payable.** Finance records a payable for every handover. The handover must state the claim, the kind of payment, the approved lines, the approved amount, the excess and the payee. A handover missing any of these is referred to a finance officer.

3.2 **One payable per claim.** A claim has one payable. A second handover for the same claim replaces the first only while nothing has been paid; otherwise it is referred to a finance officer.

## 4. Invoice validity

4.1 **Required fields.** An invoice must show an invoice number, an invoice date, the issuer, the claim number, at least one line with a part, an operation and an amount, a subtotal, GST and a total, in SGD.

4.2 **Arithmetic.** The lines must add up to the subtotal, and the subtotal plus GST must equal the total, each within SGD 0.01. A GST-registered issuer charges GST at 9% of the subtotal, within SGD 0.05. An issuer that is not GST-registered charges no GST.

4.3 **Duplicates.** An invoice whose issuer and invoice number, or whose content, match an invoice already submitted is rejected as a duplicate.

4.4 **Dates.** The invoice date may not be before the accident or after the day it is submitted.

4.5 **Claim reference.** The claim number on the invoice must be the claim it is submitted for.

An invoice that fails any of 4.1 to 4.5 is rejected and returned to the submitter with the reason.

## 5. Panel repair invoices

5.1 **Issuer.** The invoice must come from the workshop booked for the claim. An invoice from any other workshop is rejected.

5.2 **Lines.** Each invoice line's part and operation must be among the approved lines. An invoice with any other line is referred to a finance officer, who may ask the Claim Agent for a supplementary assessment.

5.3 **Amount.** The invoice total may exceed the approved amount by no more than the tolerance in 2.3. A larger invoice is referred to a finance officer. A lower invoice is paid as invoiced.

5.4 **Excess.** The policyholder pays the excess to the workshop. Finance pays the invoice total less the excess. If that is zero or less, nothing is payable and the payable is closed.

## 6. Reimbursement invoices

6.1 **Receipt.** A policyholder who repaired the car at a workshop of their choice submits that workshop's invoice, marked as paid.

6.2 **Parts.** Each invoice line must be for a part in the assessment. The operation may differ, for example a replacement where the assessment proposed a repair. An invoice with a line for any other part is referred to a finance officer.

6.3 **No cap.** The reimbursement is the invoice total less the excess. There is no other cap. If that is zero or less, nothing is payable and the payable is closed.

## 7. Payee

7.1 **Verified account.** Payment is made only to a payee account that is on record and verified. If the account is missing or not verified, the payment is held until it is verified.

## 8. Underwriting conditions and holds

8.1 **Overdue premium.** Under the condition `hold_until_premium_paid`, Finance checks the premium on the day it decides. While any instalment is still unpaid, the payment is held.

8.2 **Licence check.** Under the condition `hold_until_licence_checked`, the payment is held until a finance officer records that the driver's licence has been checked.

8.3 **Release.** A hold is released only by a recorded fact or by a named finance officer, and the release is recorded with the officer's name.

## 9. Authority

9.1 **Payment limit.** The Finance Agent may make a payment of up to SGD 5,000. A larger payment needs the recorded approval of a named finance approver.

9.2 **One payment per claim.** A claim is paid once. A further invoice on a claim that has been paid is referred to a finance officer.

9.3 **Officer payment.** A named finance officer may authorise payment of an invoice that the Finance Agent referred under sections 5.2, 5.3 or 6.2, held under section 8, or that needs approval under 9.1. The authorisation is recorded with the officer's name and a reason. It does not override a rejection, a missing or unverified payee account (7.1), or a claim already paid (9.2), and the amount is still the invoice total less the excess.

## 10. Payment and advice

10.1 **Payment run.** An approved payment is scheduled in the next payment run. Its reference is the claim number and the invoice number, so the same invoice can never be paid twice.

10.2 **Payment advice.** The payee receives an advice stating the amount, the invoice number and any excess deducted.

10.3 **Rejections and holds.** The submitter is told why an invoice was rejected or why a payment is held, and what to do next.

## 11. Decision record

11.1 Every decision records the outcome, each rule that applied with its section, the amounts, the payee and the policy version.

11.2 If the section of this policy that a decision rests on cannot be retrieved, the Finance Agent refers the invoice to a finance officer instead.
