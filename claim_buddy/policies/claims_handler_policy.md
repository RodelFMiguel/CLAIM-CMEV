# Claims Handler Policy

Policy ID: claims-handler-policy · Version 0.1.0 · Effective 2026-12-16 · Owner: Claims Operations

This policy governs how Claim Buddy handles motor own-damage claims, from the policyholder's report to a booked repair. The Claim Agent applies it, and so does any human handler who takes a case over. The numbers in this document are also held in `claims_handler_policy.yaml`. The two must always agree, and both carry the same version.

All repair prices in this version come from a synthetic reference table. They demonstrate the process and are not real repair prices.

## 1. Purpose and scope

1.1 This policy covers own-damage claims on private and commercial motor policies where the vehicle can be photographed. Claims for theft, fire, flood and total loss by write-off are handled by human handlers under separate procedures.

1.2 The aim is to settle a straight-forward claim and book the repair within one hour of the policyholder submitting the last photo, without lowering the standard of the decision.

1.3 Decisions are made by applying the rules below to recorded facts. A language model may write messages and summaries, but it never decides the route, the amount or the outcome.

## 2. Definitions

2.1 **Straight-through claim:** a claim the Claim Agent settles and books without a human or the Underwriting Agent.

2.2 **Estimate:** the repair cost range returned by the damage estimation service for the claim photos, given as low, middle and high amounts including GST.

2.3 **Middle estimate:** the midpoint of the estimate range including GST. It is the basis of every offer.

2.4 **Excess:** the deductible in the purchased policy that applies to this driver on the accident date. It includes any young, inexperienced or unnamed driver excess.

2.5 **Panel workshop:** a workshop on the insurer's approved list for the vehicle class.

2.6 **Hidden damage risk:** visible damage large enough that parts behind it, such as bumper reinforcements and retainers, may also be damaged.

## 3. Intake requirements

3.1 **Required information.** A claim needs the policy number, the vehicle registration, the driver's name, the accident date and time, a short description, whether anyone was injured, whether another party was involved, and photos of the damage.

3.2 **Photo requirements.** A claim needs at least 2 and at most 20 photos, in JPEG or PNG. The photos should include an overview of the damaged side and a close-up of each damaged area. The same photo may not be submitted twice. Where a photo records when it was taken, it must have been taken on or after the accident date and before it was submitted. A photo taken before the accident is evidence of a reused photo, and the claim goes to a human handler.

3.3 **Requests for more photos.** If the photos are too few, repeated, or show no damage the service can detect, the Claim Agent asks the policyholder for more photos. It asks at most 2 times. After that the claim goes to a human handler.

## 4. Cover checks

4.1 **Policy in force.** The policy must have been in force on the accident date. A claim on a policy that had expired, lapsed or been cancelled by then is declined, and the policyholder is told why.

4.2 **Own-damage cover.** The policy must include own-damage cover. A claim under a third-party-only or third-party, fire and theft policy is declined for own damage, and the policyholder is told why.

4.3 **Insured vehicle.** The reported vehicle must be the vehicle on the policy. A mismatch goes to a human handler; it is never declined automatically.

## 5. Damage assessment

5.1 **Estimation.** The damage estimation service identifies damaged parts and damage types from the photos. It then maps each damage type to repair operations:

- a dent calls for repair and paint;
- a scratch calls for paint;
- a crack, shattered glass or a broken lamp calls for replacement.

A replacement supersedes a repair of the same part. Only painted body parts are painted, and a replaced painted part is painted as well. Each line is priced from the reference cost table for the vehicle class, and GST of 9% is added.

5.2 **Hidden damage risk.** If a dent or crack covers 30% or more of a bumper, fender, quarter panel or door in any photo, the claim goes to a human reviewer. So does any crack on a bumper. The reviewer decides whether a workshop inspection is needed.

5.3 **Incomplete estimate.** If any damaged part cannot be priced, any confident damage cannot be placed on a part, or the service fails, the claim goes to a human handler. If no damage is detected, the Claim Agent asks for more photos under 3.3. An estimate with no damage detected is never treated as proof that there is no damage.

## 6. Routing

6.1 **Straight-through criteria.** A claim is handled straight-through only when all of the following hold:

- the policy is in force with own-damage cover and premiums paid up;
- the estimate is complete, with no hidden damage risk;
- the high estimate including GST is SGD 3,000 or less;
- the average damage confidence is at least 0.75;
- no one was injured and no other party was involved;
- the accident was reported within 24 hours;
- the policy has fewer than 2 claims in the last 12 months;
- the driver is named on the policy, at least 25 years old and licensed for at least 2 years;
- the policy was first incepted at least 60 days before the accident;
- neither the vehicle nor the policyholder is on the internal watch list.

6.2 **Underwriting referral.** The claim is referred to the Underwriting Agent when any of the following holds and nothing in 4 or 6.3 applies:

- the high estimate including GST is above SGD 3,000 and up to SGD 10,000;
- the policy was first incepted less than 60 days before the accident;
- the policy has 2 or more claims in the last 12 months;
- the driver is not named, is under 25, or has been licensed for less than 2 years;
- a premium instalment was unpaid on the accident date;
- the accident was reported more than 24 hours after it happened;
- the vehicle or policyholder is on the internal watch list;
- the average damage confidence is below 0.75.

An approval from the Underwriting Agent returns the claim to the offer step in 7. A decline is communicated as in 4. A referral to a human underwriter, or no answer, sends the claim to a human handler.

6.3 **Human handler.** The claim goes to a human handler when any of the following holds:

- the high estimate including GST is above SGD 10,000;
- the high estimate including GST is more than 60% of the sum insured, a possible total loss;
- anyone was injured or another party was involved;
- the reported vehicle is not the insured vehicle (4.3);
- there is hidden damage risk (5.2) or the estimate is incomplete (5.3);
- a photo appears to predate the accident (3.2);
- photos are still insufficient after 2 requests (3.3);
- a service the decision depends on is unavailable, or a governing section of this policy could not be retrieved.

6.4 **Order of precedence.** When several rules apply, the outcome follows this order: decline, then human handler, then a request for more photos, then underwriting referral, then straight-through. Every rule that applied is recorded, not only the one that decided the outcome.

## 7. Offer

7.1 **Offer amount.** The repair amount is the middle estimate including GST. The insurer pays the repair amount less the excess. The policyholder pays the excess to the workshop. The offer states the repair amount, the excess and the insurer's share.

7.2 **Below the excess.** If the repair amount does not exceed the excess, nothing is payable. The policyholder is told so, and the claim is closed without a tender.

7.3 **Acceptance window.** The policyholder has 15 minutes to accept or reject the offer. If there is no answer by then, a human handler follows up.

7.4 **Rejection.** A policyholder who rejects the offer may have the vehicle repaired at a workshop of their choice and claim reimbursement later. Reimbursement is the invoice amount less the excess, with no cap. The invoice must cover the damage assessed for this claim. The Finance Agent handles reimbursement under the Financial Payment Policy.

## 8. Workshop tender

8.1 **Tender.** At the same time as the offer, the Claim Agent sends a tender to up to 5 panel workshops for the vehicle class. The tender contains the photos, the damaged parts and operations, and the repair amount.

8.2 **Accept or decline only.** A workshop accepts the job at the repair amount or declines it. Counter-offers are not accepted.

8.3 **Tender window.** Workshops have 15 minutes to respond.

8.4 **No acceptance.** If no workshop accepts in the first round, the tender goes once to the remaining panel workshops for the vehicle class. If none accepts in the second round, the claim goes to a human handler.

## 9. Workshop choice and booking

9.1 **Choice.** Once the policyholder has accepted the offer and the tender round has closed with at least one acceptance, the policyholder receives the list of accepting workshops and chooses one. A round closes when every workshop in it has answered or the tender window has ended. If no choice is made within 10 minutes, a human handler follows up.

9.2 **Booking.** The chosen workshop and the policyholder receive a booking confirmation. Other accepting workshops are told they were not selected.

9.3 **Handover to finance.** The completed assessment goes to the Finance Agent. It contains the approved parts and operations, the repair amount, the excess, the insurer's share and the chosen workshop. The Finance Agent pays the workshop against its invoice under the Financial Payment Policy.

## 10. Service level

10.1 **One hour.** The target is one hour from the moment the policyholder submits the last photo to a booked repair.

10.2 **Breach.** A breach is recorded on the claim and reported to Claims Operations. It never changes a decision or an amount.

## 11. Communications

11.1 Every message to a policyholder or workshop states the decision, the amounts that apply and the reasons, in plain language.

11.2 A message never promises anything the decision does not contain. In particular, it never states an amount other than those decided.

11.3 While prices come from the synthetic reference table, every offer says that the estimate is synthetic.

## 12. Audit

12.1 Every decision is recorded on the claim with the time, the rules that applied, the sections of this policy that govern it, the policy version, and the facts it was based on.

12.2 Records are kept for at least 7 years.
