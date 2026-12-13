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

![Reminders screenshots](assets/images/example.png)

---

## Data and privacy

Everything is stored on the phone and the tool works fully offline. Nothing leaves the device unless you choose to sign in to sync to [Reminders Web](https://github.com/zacksimpson/reminders-web). There are no analytics, tracking, or advertising.

If you sign in, your email address and password go to Google Firebase Authentication, and your lists, tasks and settings are stored in a Firestore database in a Firebase project run by the developer (same account as the Reminders web app). Syncing runs when the tool opens and about every 30 minutes while you are signed in and online. Signing out stops syncing.

---

## Support

If any of my tools have been useful to you, I'd love to hear from you! Feel free to reach out [here](mailto:zacksimpson24@gmail.com). Another way to support is to [consider sponsoring](https://github.com/sponsors/zacksimpson). Either way, it means a lot!

---

## Credits

* [The Light Phone](https://www.thelightphone.com): for building a phone worth making tools for
