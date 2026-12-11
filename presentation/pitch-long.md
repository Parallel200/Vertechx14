# Full pitch

## 1. What we built (over the video)
**Varun**
> We built a complete exam system that runs with no internet. The software, the security, even the operating system.
>
> Every centre gets its own paper. It takes 3 of 5 trustees and 2 of 3 time services to open it. One less, and nothing opens.
>
> This centre has no internet. 17 words, two PINs, and the exam starts.
>
> We built our own exam operating system. No desktop, no other apps, one screen. Before it gets the paper, it has to prove nothing was changed. We changed one line. It was refused.

**Abhiram**
> Change one answer after the exam. Rejected.
>
> Copy the questions by hand, even reword them. We still trace the paper, and the centre it was made for.

## 2. The live call
**Varun**
> That was recorded. So let's do it live.
>
> One in five centres may have no internet. Think of a rural centre. The Wi-Fi on this laptop is off. The locked paper is already on it. The trustees have approved.

*The phone rings. Abhiram answers on speaker and types the words as they're read.*

**Varun, after the last word**
> 17 words. Two PINs.

*Abhiram enters the PINs and presses Unlock, then Start. The paper opens.*

> That centre just started its exam with a phone call.
>
> It doesn't have to be a phone. It could be an SMS, or the radio. The same 17 words start every centre, so one radio announcement could start the whole country.

## 3. How it all connects (the diagram)
**Abhiram, pointing**
> Three things move. Papers go out, 17 words come in, signed answers go back.
>
> **One.** The exam body makes a different paper for every centre, locks each one, and sends it days early. So on exam morning, there's no paper left to send.
>
> **Two.** The key is split between five trustees and three time services. Bribe all five trustees, and it still doesn't open. When enough of them approve, the whole key fits in 17 words. The same 17 words work for every centre, but each centre also needs its own two PINs.

**Varun, pointing at the student PCs**
> Inside the centre, one computer serves every student PC over the local network. Both sides check each other. The student PC proves it started our exact system. The centre computer proves it belongs to the exam body. Only then does the paper move, and it's encrypted on the way.

**Abhiram**
> **Three.** Every student PC signs its answers. The centre signs one small record covering all of them. The exam body checks every signature itself, so it doesn't have to trust the centre.
>
> And look at what's missing. No centre is connected to another. If one goes down, the rest keep going. Steal one centre's computer, and you have one locked paper.

## 4. The numbers
**Abhiram**
> This is one laptop, with made-up data, at the size of NEET.
>
> 5,400 papers locked in under half a second. We went ten times bigger than that, 54,000 papers. Under 4 seconds.
>
> To start the exam, each centre needs 23 bytes. That's the same for 500 centres or 54,000.
>
> A thousand students opened the exam at the same moment on one centre computer. About 2 seconds, no errors.
>
> 22.79 lakh answer sheets, signed for in 10 seconds. The exam body checked all 5,400 centre records in under half a second.
>
> And leaks. We took 5 reworded questions and searched 5,400 papers. Right paper first, 300 times out of 300.

## 5. How far we took it
**Varun**
> Then we attacked it. Wrong PINs, a changed PC, an edited answer, a deleted log entry. Every one was caught. Those checks are part of 422 automatic tests.
>
> We took it to AWS. We changed one line on a centre computer there, and AWS refused to give it the key.
>
> And we read the real tenders. In this year's NTA tender, the paper reaches the centre one hour before the exam. Ours is there days before, and locked.

## 6. Money and the ask
**Varun**
> Can it fit NEET? 1,000 centres, 250 seats, 10 shifts. That's 25 lakh seats, for 22.79 lakh students.
>
> We'd run the whole exam. The exam body keeps the answer key, does the scoring and announces the results.
>
> We'd start with 50,000 students, and grow to a share of a national exam. At 5 lakh students, we estimate it costs 215 rupees a student. We'd charge 250.
>
> Give us one mock test at 10 centres. Pick any one, and turn off its internet.

Prices and costs are our estimates. See the [financial report](financial-report.md) for sources, and [test results and limits](../docs/testing.md) for every number.
