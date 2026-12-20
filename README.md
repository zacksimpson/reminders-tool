# Reminders

A simple task management tool for the Light Phone III.

Organize tasks into lists, add due dates and times, check things off as you go, and get notified when it matters.

![Reminders on the Light Phone III](assets/images/light-phone.jpg)

*Image credit: Light (thanks for this!)*

---

## Features

* Organize tasks into multiple lists
* Add due dates, times and subtasks to any task
* Set recurring reminders for routine tasks
* Today view shows all tasks due today
* View all your time-bound tasks in one place in the Upcoming list
* Get alerts at a task's due time, as well as an optional morning summary alert
* Manage your tasks from anywhere by connecting to the desktop companion, [Reminders Web](https://github.com/zacksimpson/reminders-web)
* Optionally sync with Apple Reminders through the Mac bridge in [apple-reminders-bridge](apple-reminders-bridge/README.md), so the same tasks show up on your iPhone, iPad and Mac

![Reminders screenshots](assets/images/example.png)

---

## Data and privacy

Everything is stored on the phone and the tool works fully offline. Nothing leaves the device unless you choose to sign in to sync to [Reminders Web](https://github.com/zacksimpson/reminders-web). There are no analytics, tracking, or advertising.

If you sign in, your email address and password go to Google Firebase Authentication, and your lists, tasks and settings are stored in a Firestore database in a Firebase project run by the developer (same account as the Reminders web app). Syncing runs when the tool opens and about every 30 minutes while you are signed in and online. Signing out stops syncing.

If you run the optional Apple Reminders bridge on a Mac, that Mac program signs in to the same account, reads the same lists and tasks, and writes them to Apple Reminders on that Mac, from where iCloud syncs them to your Apple devices. The bridge runs only where and when you run it, and the password you give it goes to Firebase Authentication only.

---

## Apple Reminders (optional)

The phone cannot talk to Apple Reminders directly, so an optional bridge runs on a Mac instead. It uses the [remindctl](https://github.com/steipete/remindctl) CLI (the same tooling the Hermes Agent Apple Reminders skill uses) and the same sync account as above, and iCloud carries changes to your other Apple devices. Nothing syncs to Apple unless you run the bridge yourself on a Mac signed in to iCloud. Setup, options and limitations are documented in [apple-reminders-bridge/README.md](apple-reminders-bridge/README.md).

---

## Support

If any of my tools have been useful to you, I'd love to hear from you! Feel free to reach out [here](mailto:zacksimpson24@gmail.com). Another way to support is to [consider sponsoring](https://github.com/sponsors/zacksimpson). Either way, it means a lot!

---

## Credits

* [The Light Phone](https://www.thelightphone.com): for building a phone worth making tools for
