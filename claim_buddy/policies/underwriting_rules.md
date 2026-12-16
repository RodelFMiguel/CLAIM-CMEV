# Underwriting Rules for Claim Referrals

Policy ID: underwriting-rules · Version 0.1.0 · Effective 2026-12-16 · Owner: Motor Underwriting

These rules govern how the Underwriting Agent reviews a motor own-damage claim that the Claim Agent has referred under section 6.2 of the Claims Handler Policy. A human underwriter who takes a referral over applies the same rules. The numbers in this document are also held in `underwriting_rules.yaml`. The two must always agree, and both carry the same version.

All figures in this version are placeholders for the team to confirm.

## 1. Purpose and scope

1.1 A referral asks one question: may this claim continue to the offer, and on what conditions? The Underwriting Agent does not re-estimate the damage, set the offer amount or talk to the policyholder. The Claim Agent does those things once the claim comes back.

1.2 Decisions are made by applying the rules below to recorded facts. A language model may write the underwriter's note, but it never decides the outcome, the conditions or the excess.

## 2. Definitions

2.1 **Approve:** the claim returns to the Claim Agent's offer step with no conditions.

2.2 **Approve with conditions:** the claim returns to the offer step, and each condition is recorded on the claim. Finance must meet every payment condition before it pays.

2.3 **Decline:** the claim is not covered. The Claim Agent tells the policyholder the reason given in the decision.

2.4 **Refer to a human underwriter:** the agent does not decide. The Claim Agent hands the claim to a human handler.

2.5 **Risk factor:** a fact in section 6 that does not by itself stop a claim, but adds risk points.

## 3. Evidence

3.1 **Own facts.** The Underwriting Agent reads the policy, cover, excess, claims history and watch list facts itself from the policy administration system, as at the accident date. It does not rely on the copies the Claim Agent sends.

3.2 **Damage evidence.** The agent uses the damage estimate the Claim Agent sends. The estimate must be complete, with a high amount including GST.

3.3 **Missing evidence.** If any of these facts cannot be read, or the estimate is incomplete, the agent refers the claim to a human underwriter. It never decides on partial evidence.

## 4. Declines

4.1 **Cover re-check.** If the policy was not in force on the accident date, or does not include own-damage cover, the claim is declined. If the reported vehicle does not match the insured vehicle, the claim is referred to a human underwriter.

4.2 **Premium beyond the grace period.** A premium instalment unpaid for more than 30 days on the accident date means the claim is declined. A premium overdue by 30 days or fewer is a condition under 7.2, not a decline.

## 5. Referrals to a human underwriter

5.1 **Watch list.** If the vehicle or the policyholder is on the internal watch list, the claim is referred to a human underwriter. The reason is recorded for the underwriter only and is never shown to the policyholder.

5.2 **Very new policy.** If the policy was first incepted less than 14 days before the accident, the claim is referred.

5.3 **Frequent claims.** If the policy has 3 or more claims in the last 12 months, not counting declined or withdrawn claims, the claim is referred.

5.4 **Very late report.** If the accident was reported more than 72 hours after it happened, the claim is referred.

5.5 **Weak damage evidence.** If the average damage confidence is below 0.75, the claim is referred. Underwriting cannot make weak photo evidence stronger.

5.6 **Too many risk factors.** If the risk factors in section 6 add up to 4 points or more, the claim is referred.

## 6. Risk factors

6.1 Each fact below adds the points shown:

- the policy was first incepted less than 60 days before the accident: 2 points;
- the policy has 2 claims in the last 12 months: 2 points;
- the accident was reported more than 24 hours after it happened: 1 point;
- the driver is not named on the policy: 1 point;
- the driver is under 25: 1 point;
- the driver has been licensed for less than 2 years: 1 point;
- a premium instalment was unpaid on the accident date: 1 point;
- the high estimate including GST is above SGD 3,000: 1 point;
- the high estimate including GST is above SGD 6,000: 1 more point.

6.2 Risk points below 4 allow approval under section 7.

## 7. Approval and conditions

7.1 **Driver excess.** When the driver is under 25, licensed for less than 2 years, or not named, the excess is the total that the policy's excess schedule sets for that driver. The decision states that total, and the Claim Agent uses it in the offer.

7.2 **Premium within the grace period.** When a premium is overdue by 30 days or fewer, the claim is approved on condition that Finance holds payment until the overdue premium is received.

7.3 **Unnamed driver.** When the driver is not named, the claim is approved on condition that Finance holds payment until the driver's licence has been checked.

7.4 **Claims history.** When the policy has 2 claims in the last 12 months, the claim is approved on condition that the policy is flagged for review at renewal.

7.5 A claim that meets none of 4 and 5 is approved. It is approved with conditions when any of 7.1 to 7.4 applies, and approved without conditions otherwise.

## 8. Decision record

8.1 Every decision records the outcome, each rule that applied with its section, the risk points, the conditions, the excess, the rules version and the facts read under 3.1.

8.2 If the section of these rules that a decision rests on cannot be retrieved, the agent refers the claim to a human underwriter instead.

8.3 A reason given to the policyholder is written for them. It never mentions the watch list or the risk points.

## 9. Response time

9.1 The Underwriting Agent answers a referral within 5 minutes, so that the claim can still meet the one-hour target in the Claims Handler Policy.
