# The vision behind AIVoiceControl

**English** · [Français](VISION.fr.md)

> A free voice assistant for the computer, which acts on the desktop by voice, in French as well as in English, without the user losing control of their data.

## Where things stand

Assistants that can act on the computer by voice are arriving from the big vendors. But, at the end of 2026:

- they are **paid**, or limited to subscriptions that reach several hundred dollars a month;
- they run **on their vendor's servers, outside Europe**, and some of them watch the screen to act;
- they are **tied to one system**, macOS or Windows. The most advanced one is not even offered in Europe, and another one's wake word only understands English;
- **on Linux**, there is little more than prototypes.

AIVoiceControl wants to offer the other way: a free assistant that respects its users, and that works first where the others do not go.

## Who it is for

The assistant is meant for the **general public**, and especially for **people who cannot use a keyboard and a mouse**. Hands-free mode is the first step: the assistant wakes up to its name and acts without anything being touched. The goal is that, in time, everything can be done by voice.

Its first users will be Linux users, often advanced ones. The general public and many people with disabilities work on Windows: this is why Windows is not left out, even though Linux remains the priority.

## The pillars

**Free software.** AIVoiceControl is released under the AGPL-3.0 licence. The code is open: anyone can check what the assistant does, and the promises about data can be verified instead of taken on trust. The licence also guarantees that the assistant and its modified versions will stay free, including when they are offered as an online service.

**You know when and where your data goes.** This is the principle behind the whole design. For each of the three stages, transcribing the voice, the language model and the voice that answers, the user chooses where it runs: on their own computer or at a provider, according to their privacy needs. Nothing leaves before the request is finished, and nothing leaves without the user knowing. To understand a window, the assistant reads its content through the desktop's accessibility and drives applications through their own tools, rather than filming the screen: less data goes out, and actions are more precise.

**The user stays in control.** Safety is ensured by the application, never by the AI model. Permissions are set for each model, risky actions are confirmed, and a journal keeps track of what was actually done.

**Linux and free software first.** The assistant is designed for Linux, where nothing equivalent exists, and it also works on Windows.

**French on a par with English.** Dictation, commands and answers work as well in French as in English. The assistant is not an English product translated as an afterthought.

## What sets it apart

- **No imposed provider.** The user chooses their model: on their own computer, at an online provider, or tomorrow on a European server. The tools rely on MCP, an open standard.
- **Affordable for every budget.** The assistant works with free models, and on modest computers.
- **Open to applications.** Any application can plug into the assistant through MCP. LibreOffice, GIMP, VSCodium and others are already driven by voice, and the developer of an application is already taking part in the trials.

## Our commitments

- **No mandatory account.** Running on your own computer, or with the provider of your choice, will always be possible without an account.
- **No telemetry.** The assistant reports nothing about its use, to anyone.
- **Screenshots avoided.** The assistant does without them as long as it can. If it ever has to take one, for an application it cannot read otherwise, the user is always warned.

## In the long run: a European server

The distant goal, which is not a promise, is to offer a **self-hosted server in Europe**, with the data stored in Europe. It would provide the three stages, transcription, language model and voice, for those who cannot or do not want to run everything on their own computer.

This server will be funded by its users, once the community is large enough to make it possible. An account will then be needed to use it, but it will never be required to use the assistant.
