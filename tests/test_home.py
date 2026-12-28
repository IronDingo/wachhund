"""Coming and going: when it arms itself, whom it knows, and that nobody else can use it. With a turned clock, and with
stand-ins for Tailscale, the phone and the network.

  .venv/bin/python -m unittest tests.test_home        (four minutes; no camera, nothing leaves the laptop)
"""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import stage                        # noqa: E402  (first: it keeps the real laptop out)
import home                         # noqa: E402
import util                         # noqa: E402
from bot import Order               # noqa: E402
from clockwork import House         # noqa: E402

PERSON = (0.4, 0.2, 0.6, 0.95)
ADDRESS = stage.PHONE
PHONE = {'name': 'phone', 'addresses': [ADDRESS, 'fd7a:115c:a1e0::7'], 'router': 'his router'}


class Case(unittest.TestCase):

    def house(self, phone='here', seconds=30, **kw):
        """/phone and /auto have been set up, and he is at home."""
        h = House(**kw)
        self.addCleanup(h.close)
        h.w.loud.turn(True)
        util.save(h.home / 'state/phone.json', PHONE)
        h.w.him.phone, h.w.him.seconds, h.phone = PHONE, seconds, phone
        h.w.outage.ready = lambda: True
        return h

    def until(self, h, test, limit, **kw):
        start = h.clock.t
        while not test():
            self.assertLess(h.clock.t - start, limit, h.texts())
            h.run(1, **kw)
        return h.clock.t - start

    def away(self, **kw):
        """He has left with his phone, and it armed itself."""
        h = self.house(**kw)
        h.run(70)
        h.phone = 'out'
        self.until(h, lambda: h.w.mode == 'armed', 500)
        h.run(5)
        self.assertEqual(len(h.heard('🟢 Armed by myself')), 1)
        h.chat.said.clear()
        return h

    def loud(self, h):
        return [text for _, text, loud in h.texts() if loud]


class Leaving(Case):

    def test_he_leaves(self):
        """The phone answers only from elsewhere for five minutes, and the laptop is locked: it arms itself, and he gets
        one silent message with the photo and the button that switches it off again."""
        h = self.house()
        h.run(120)
        h.phone = 'out'
        h.run(290)
        self.assertEqual((h.w.mode, h.chat.said), ('off', []))
        self.assertLess(self.until(h, lambda: h.w.mode == 'armed', 500), 80)
        h.run(6)
        (_, text, loud, photo), = h.chat.said
        self.assertRegex(text, r'^🟢 Armed by myself, because your phone left at 08:0[23], .*This is what I see\.$')
        self.assertTrue(photo and not loud)

    def test_what_is_no_leaving(self):
        """Its battery is empty, it sleeps or its Tailscale is off; it is back within five minutes; the laptop is in
        another network, for example in a café; /auto was never set up."""
        def silent(h):
            h.phone = ''
            h.run(3 * 3600, camera=False)

        def now_and_then(h):
            for _ in range(20):
                h.phone = 'out'
                h.run(280)
                h.phone = 'here'
                h.run(70)

        def in_a_cafe(h):
            h.phone, h.router = 'out', 'another one'
            h.run(3 * 3600, camera=False)

        def never_set_up(h):
            h.w.him.phone, h.phone = None, 'out'
            h.run(3 * 3600, camera=False)
        for what in (silent, now_and_then, in_a_cafe, never_set_up):
            with self.subTest(what.__name__):
                h = self.house()
                h.run(70)
                what(h)
                self.assertEqual((h.w.mode, h.chat.said), ('off', []))

    def test_not_locked(self):
        """Somebody may be at the laptop, so it doesn't arm, and says so once. If the lock closes in time, it does."""
        h = self.house()
        h.lock = ('Hyprland a', False)
        h.run(70)
        h.phone = 'out'
        h.run(600)
        self.assertEqual((h.w.mode, h.chat.said), ('off', []))
        h.run(3600, camera=False)
        (_, text, loud, _), = h.chat.said
        self.assertIn('the laptop isn’t locked. So I don’t arm myself.', text)
        self.assertFalse(loud)
        h.lock = ('Hyprland a', True)                               # it said that it doesn't, so it doesn't
        h.run(3600, camera=False)
        self.assertEqual((h.w.mode, len(h.chat.said)), ('off', 1))
        h.order('arm', 'now')                                          # the button under that message
        h.run(5)
        self.assertEqual((h.w.mode, len(h.heard('🟢 Armed'))), ('armed', 1))
        h = self.house()
        h.lock = ('Hyprland a', False)
        h.run(70)
        h.phone = 'out'
        h.run(600)
        h.lock = ('Hyprland a', True)                               # the screen locks itself after a while
        h.run(65)
        self.assertEqual(h.w.mode, 'armed')

    def test_a_warning_is_no_ring(self):
        """After /arm it rings if something weakens the watch. When it arms itself, it may be wrong, and he asleep."""
        h = self.house()
        h.power = (False, 80)
        h.run(70)
        h.phone = 'out'
        h.run(400)
        (_, text, loud, _), = h.chat.said
        self.assertIn('🔋 The laptop is not plugged in', text)
        self.assertFalse(loud)
        h.order('disarm')
        h.order('arm', 'now')
        h.run(8)
        self.assertEqual([loud for _, loud in h.heard('not plugged in')], [False, True])

    def test_at_night(self):
        """Phones may drop the Wi-Fi in their sleep, and then they answer from the mobile network."""
        h = self.house(start='2026-12-28 01:00')
        h.run(70)
        h.phone = 'out'
        h.run(8 * 3600, camera=False)
        (_, text, loud, _), = h.chat.said
        self.assertIn('at night it may only have dropped the Wi-Fi while you sleep. So I don’t arm myself.', text)
        self.assertEqual((h.w.mode, loud), ('off', False))
        h.phone = 'here'
        h.run(400)
        h.phone = 'out'                                             # and now he goes to work
        h.run(400)
        self.assertEqual(h.w.mode, 'armed')

    def test_he_switches_it_off_from_afar(self):
        """A friend is in the flat. It stays off until the phone has been at home again."""
        h = self.away()
        h.order('disarm')
        h.run(6 * 3600, camera=False)
        self.assertEqual((h.w.mode, len(h.chat.said)), ('off', 1))
        h.phone = 'here'
        h.run(400)
        h.phone = 'out'
        h.run(400)
        self.assertEqual(h.w.mode, 'armed')

    def test_its_wifi_is_off(self):
        """He is at home, but the phone answers over the mobile network. It armed itself by mistake; he unlocks the
        laptop, and that must be the end of it. He hears once why it can't do its work."""
        h = self.away()
        h.lock = ('Hyprland a', False)
        h.run(4)
        self.assertEqual(h.w.mode, 'off')
        h.lock = ('Hyprland a', True)
        h.run(6 * 3600, camera=False)
        self.assertEqual((h.w.mode, [loud for _, loud in h.heard('perhaps its Wi-Fi is off')]), ('off', [False]))

    def test_a_start_while_he_is_out(self):
        """It doesn't know whether he wanted it off, so it asks."""
        h = self.house(phone='out')
        h.run(3 * 3600, camera=False)
        self.assertEqual((h.w.mode, [loud for _, loud in h.heard('I had not seen it at home')]), ('off', [False]))

    def test_a_phone_that_never_answers_again(self):
        """It would never arm itself again, and he wouldn't know. A night with a phone that is off is no news."""
        h = self.house()
        h.run(70)
        h.phone = ''
        h.run(11 * 3600, camera=False)
        self.assertEqual(h.chat.said, [])
        h.run(40 * 3600, camera=False)
        self.assertEqual([loud for _, loud in h.heard('Is Tailscale on there?')], [False])
        self.assertIn('has not answered since', h.w.status())

    def test_few_looks(self):
        """Every look wakes the phone. While it is out and nothing waits, one in five minutes is enough."""
        h = self.away()
        h.looks.clear()
        h.run(3600, camera=False)
        self.assertLessEqual(len(h.looks), 13)


class Coming(Case):

    def comes_in(self, h, seconds=4):
        """Somebody. The photo has to go out at once in any case."""
        h.person = PERSON
        h.run(seconds)
        (t, text, loud, photo), = [m for m in h.chat.said if '🚨 Person' in m[1]]
        self.assertTrue(photo)
        return loud

    def test_he_comes_home(self):
        """The phone is found some seconds after he was seen: nothing rang, and it is off. That message rings, with the
        photo: if it wasn't him, he sees it."""
        h = self.away()
        self.assertFalse(self.comes_in(h))
        h.phone = 'here'
        h.run(3)
        self.assertEqual(h.w.mode, 'off')
        said = [(text, photo) for _, text, loud, photo in h.chat.said if loud]
        self.assertEqual(len(said), 1, h.texts())
        self.assertRegex(said[0][0], r'^⚪ Disarmed: your phone has come home, \d seconds after I saw you\.')
        self.assertTrue(said[0][1])
        h.run(60)
        self.assertEqual((h.w.mode, len(self.loud(h))), ('off', 1))
        h.phone = 'out'                                             # and he leaves again
        h.run(400)
        self.assertEqual(h.w.mode, 'armed')

    def test_a_burglar(self):
        """It rings after 30 seconds. From then on the phone alone switches nothing off: he may be running home."""
        for phone in ('out', ''):
            with self.subTest(phone=phone):
                h = self.away()
                h.phone = phone
                self.assertFalse(self.comes_in(h))
                h.run(23)
                self.assertEqual(self.loud(h), [])
                h.run(5)
                (_, text, _, photo), = [m for m in h.chat.said if m[2]]
                self.assertIn('🚨 Person', text)
                self.assertTrue(photo)
                h.person, h.phone = None, 'here'
                h.run(60)
                h.person = PERSON
                h.run(2)
                self.assertEqual((h.w.mode, len(self.loud(h))), ('armed', 2), h.texts())

    def test_the_phone_stayed_in_the_flat(self):
        """The last time he took it with him, now he forgot it and armed by hand. It is here all the time; or it loses
        the Wi-Fi for some minutes; or it sleeps without Wi-Fi for hours, and the photo of the burglar wakes it."""
        for case, loses in (('here', ()), ('naps', (60, 250, 70, 250, 70, 250, 70)), ('sleeps', (700, 3600))):
            with self.subTest(case):
                h = self.away()
                h.phone = 'here'
                h.order('disarm')
                h.run(70)
                h.order('arm', 'now')
                h.run(5)
                for k, seconds in enumerate(loses):
                    h.phone = 'out' if k % 2 else 'here'
                    h.run(seconds, camera=False)
                h.run(8)
                h.chat.said.clear()
                self.assertFalse(self.comes_in(h))
                h.phone = 'here'
                h.run(30)
                self.assertEqual((h.w.mode, ['Person' in text for text in self.loud(h)]), ('armed', [True]), h.texts())

    def test_he_armed_it_by_hand(self):
        """And took the phone with him."""
        h = self.house()
        h.run(70)
        h.order('arm', 'now')
        h.run(120, camera=False)
        h.phone = 'out'
        h.run(3600, camera=False)
        h.run(8)
        h.chat.said.clear()
        self.comes_in(h)
        h.phone = 'here'
        h.run(3)
        self.assertEqual((h.w.mode, len(self.loud(h))), ('off', 1), h.texts())

    def test_a_short_trip(self):
        """He comes back in the very minute in which it has armed itself."""
        h = self.house()
        h.run(70)
        h.phone = 'out'
        self.until(h, lambda: h.w.mode == 'armed', 500)
        h.phone = 'here'
        h.run(8)
        self.assertFalse(self.comes_in(h))
        h.run(3)
        self.assertEqual((h.w.mode, len(self.loud(h))), ('off', 1), h.texts())

    def test_he_had_been_out_before(self):
        """He came home while it was switched off, armed it by hand again, and went out without the phone. That it's at
        home now is no homecoming."""
        for case in ('switched off from afar', 'left unlocked'):
            with self.subTest(case):
                h = self.away()
                h.order('disarm')
                if case == 'left unlocked':
                    h.phone = 'here'
                    h.run(310, camera=False)
                    h.order('arm', 'now')
                    h.run(10)
                    h.order('disarm')                               # he has forgotten something, and leaves again
                    h.phone, h.lock = 'out', ('Hyprland a', False)
                    h.run(500, camera=False)
                    h.phone, h.lock = 'here', ('Hyprland a', True)
                    h.run(310, camera=False)
                h.phone = 'here'
                h.run(20)
                h.order('arm', 'now')                               # in the first case it hasn't looked since
                h.run(310 if case == 'switched off from afar' else 1, camera=False)
                h.run(8)
                h.chat.said.clear()
                self.assertFalse(self.comes_in(h))
                h.run(30)
                self.assertEqual((h.w.mode, ['Person' in text for text in self.loud(h)]), ('armed', [True]), h.texts())

    def test_he_came_home_before_it_was_armed(self):
        """He came home and it knew him. A minute later he armed it by hand and went out again, without the phone."""
        h = self.away()
        self.comes_in(h)
        h.phone = 'here'
        h.run(60)
        self.assertEqual(h.w.mode, 'off')
        h.person = None
        h.order('arm', 'now')
        h.run(8)
        h.chat.said.clear()
        self.assertFalse(self.comes_in(h))
        h.run(30)
        self.assertEqual((h.w.mode, ['Person' in text for text in self.loud(h)]), ('armed', [True]), h.texts())

    def test_a_return_counts_for_ten_minutes(self):
        """The phone is back, but nobody came in: he is at a neighbour's, for example. He hears once that it stays
        armed. Whoever comes in after that may be somebody else, also if the phone has fallen silent meanwhile."""
        for later, news in (('here', [False]), ('', [])):
            with self.subTest(later=later):
                h = self.away()
                h.phone = 'here'
                h.run(300, camera=False)
                self.assertEqual(h.heard('at home for ten minutes'), [])
                h.phone = later
                h.run(700, camera=False)
                self.assertEqual([loud for _, loud in h.heard('at home for ten minutes')], news)
                h.run(8)
                h.chat.said.clear()
                self.comes_in(h)
                h.run(30)
                self.assertEqual((h.w.mode, ['Person' in text for text in self.loud(h)]), ('armed', [True]), h.texts())

    def test_he_unlocks_the_laptop(self):
        h = self.away()
        self.comes_in(h)
        h.lock = ('Hyprland a', False)
        h.run(40)
        self.assertEqual((h.w.mode, ['unlocked with your password' in text for text in self.loud(h)]), ('off', [True]))

    def test_he_switches_it_off_with_the_button(self):
        h = self.away()
        self.comes_in(h)
        h.order('disarm')
        h.run(40)
        self.assertEqual((h.w.mode, self.loud(h)), ('off', []))

    def test_somebody_touches_the_laptop(self):
        """These seconds are no protection for that: it rings at once, as ever, and the other ring comes, too."""
        h = self.away()
        self.comes_in(h)
        h.power = (False, 80)
        h.run(2)
        self.assertEqual(['Power gone' in text for text in self.loud(h)], [True])
        h.run(28)
        self.assertEqual(len(self.loud(h)), 2, h.texts())

    def test_it_waits_only_if_all_is_well(self):
        """Otherwise it rings at once, as without /auto: if he wants that, if smashing the laptop within these seconds
        would silence it (he hasn't set up the app ntfy, or no warning lies there), if Telegram is away, or if something
        breaks."""
        def nothing(h):
            h.w.him.phone = None

        def zero(h):
            h.w.him.seconds = 0

        def no_app(h):
            h.w.loud.turn(False)

        def no_net(h):
            h.w.outage.ready = lambda: False

        def no_telegram(h):
            h.chat.lost_at = h.clock.time()

        def a_mistake(h):
            h.w.outage.hurry = None
        for what in (nothing, zero, no_app, no_net, no_telegram, a_mistake):
            with self.subTest(what.__name__):
                h = self.away()
                what(h)
                self.assertTrue(self.comes_in(h, 1), h.texts())

    def test_a_mistake_in_here(self):
        """The rest of the watch goes on: power, lid and lock. He hears of it once."""
        h = self.away()
        h.w.him.watch = None
        h.run(60)
        self.assertEqual([loud for _, loud in h.heard('Something in me broke')], [True])
        h.power = (False, 80)
        h.run(2)
        self.assertEqual([loud for _, loud in h.heard('Power gone')], [True])
        h.lock = ('Hyprland a', False)
        h.run(3)
        self.assertEqual(h.w.mode, 'off')

    def test_auto_is_switched_off_while_it_waits(self):
        h = self.away()
        self.comes_in(h)
        h.order('auto', 'off')
        h.run(28)
        self.assertEqual((h.w.mode, len(self.loud(h))), ('armed', 1), h.texts())

    def test_it_is_restarted_while_it_waits(self):
        """What waited rings at once, and after that the phone counts no more."""
        h = self.away()
        self.comes_in(h)
        again = House(home=h.home)
        self.addCleanup(again.close)
        again.phone = 'here'
        again.w.outage.ready = lambda: True
        again.w.restore()
        again.run(2)
        self.assertEqual(['🚨 Person' in text for text in self.loud(again)], [True], again.texts())
        again.run(6)
        again.chat.said.clear()
        self.assertTrue(self.comes_in(again))
        third = House(home=h.home)                                  # and once more, now that it has rung
        self.addCleanup(third.close)
        third.w.outage.ready = lambda: True
        third.w.restore()
        third.run(8)
        third.chat.said.clear()
        self.assertTrue(self.comes_in(third))
        self.assertEqual(third.w.mode, 'armed')

    def test_it_is_restarted_while_he_is_out(self):
        """It still knows whether he took the phone with him this time, or forgot it, and later it fell asleep."""
        for case, stays, mode in (('took it', 60, 'off'), ('forgot it', 700, 'armed'), ('just armed', 0, 'armed')):
            with self.subTest(case):
                h = self.away()                                     # the last time he took it
                h.phone = 'here'
                h.order('disarm')
                h.run(310)
                h.order('arm', 'now' if stays else '')
                h.run(stays or 5, camera=False)
                h.phone = 'out'
                h.run(500 if stays else 1, camera=False)
                again = House(home=h.home)
                self.addCleanup(again.close)
                again.phone = 'out'
                again.w.outage.ready = lambda: True
                again.w.restore()
                again.run(400, camera=False)
                again.run(8)
                again.chat.said.clear()
                self.assertFalse(self.comes_in(again))
                again.phone = 'here'
                again.run(30)
                self.assertEqual((again.w.mode, len(self.loud(again))), (mode, 1), again.texts())

    def test_at_night(self):
        """Somebody moves in the dark and switches the lamp on: that waits as well."""
        for him in (True, False):
            with self.subTest(him=him):
                h = self.house()
                h.run(70)
                h.phone = 'out'
                h.run(400, camera=False)
                self.assertEqual(h.w.mode, 'armed')
                h.run(8, light=0.15)
                h.chat.said.clear()
                h.run(3, light=0.15, ball=True)
                h.run(3)
                for words in ('Movement in the dark', 'A light went on'):
                    self.assertEqual([loud for _, loud in h.heard(words)], [False], h.texts())
                h.phone = 'here' if him else 'out'
                h.run(30)
                self.assertEqual(h.w.mode, 'off' if him else 'armed')
                self.assertEqual(['A light went on' in text for text in self.loud(h)], [not him])

    def test_while_muted(self):
        """The ring that waited isn't lost: it comes when the mute ends."""
        h = self.away()
        h.order('mute', '2')
        h.person = PERSON
        h.run(5)
        h.person = None
        h.run(130)
        self.assertEqual([loud for _, loud in h.heard('While I was muted')], [True])

    def test_the_net_under_the_wait(self):
        """If the laptop is smashed while the ring waits, the warning at ntfy.sh is due soon, not in 15 minutes."""
        h = self.away()
        self.assertEqual(h.w.outage.soon, None)
        self.comes_in(h)
        self.assertEqual(h.w.outage.soon, 60)
        h.run(28)
        self.assertEqual(h.w.outage.soon, None)
        h = self.away()
        self.comes_in(h)
        h.phone = 'here'
        h.run(3)
        self.assertEqual((h.w.mode, h.w.outage.soon), ('off', None))

    def test_the_phone_says_so_itself(self):
        """A shortcut on the phone calls /coming when he is near. Only this phone may say it, and only if it was out."""
        def says(h, device):
            answers = []
            h.w.orders.put(Order('coming', reply=lambda text, **more: answers.append(text), data=device))
            h.run(1)
            return answers[0]
        h = self.away()
        for device in (None, '', '100.64.0.8'):
            self.assertIn('Only the phone', says(h, device))
        self.assertIn('I take it that it’s you', says(h, 'fd7a:115c:a1e0::7'))
        self.comes_in(h)                                            # the phone still answers from the mobile network
        self.assertEqual((h.w.mode, len(self.loud(h))), ('off', 1), h.texts())
        h = self.house()                                            # a burglar finds the phone in the flat
        h.run(70)
        h.order('arm', 'now')
        h.run(5)
        self.assertIn('changes nothing', says(h, ADDRESS))
        self.comes_in(h)
        self.assertIn('changes nothing', says(h, ADDRESS))
        h.run(28)
        self.assertEqual((h.w.mode, len(self.loud(h))), ('armed', 1), h.texts())


class OnSilent(Case):
    """Together with the ring on silent, and with a laptop that barks by itself."""

    def loud(self, h):
        """What rang on silent since the last time."""
        return [news[0].split(',')[0] for news in h.rang() if news]

    def away(self, bark=0):
        h = super().away()
        h.w.loud.on, h.w.cfg['alerts']['bark_after_seconds'], h.made = True, bark, []
        h.w.sound = mock.Mock(on=False, warn=lambda: h.made.append('warn'), siren=lambda: h.made.append('siren'))
        h.rang()
        return h

    def walks(self, h, seconds):
        for n in range(seconds):
            h.person = (n % 4 / 5, 0.2, n % 4 / 5 + 0.2, 0.95)
            h.run(1)

    def test_somebody_comes_in(self):
        """That ring waits as well. Then his phone announces him: an automation did that, and nobody has looked at
        anything, so it rings on."""
        h = self.away()
        self.walks(h, 28)
        self.assertEqual(self.loud(h), [])
        self.walks(h, 5)
        self.assertEqual(self.loud(h), ['Person'])
        h.w.orders.put(Order('coming', data=ADDRESS, by='the live page'))
        h.run(1)
        self.assertEqual(h.rang(), [])
        h.order('status')
        h.run(1)
        self.assertEqual(h.rang(), [None])

    def test_he_comes_home(self):
        """Nothing rings on silent, and the laptop doesn't bark at him."""
        h = self.away(bark=4)
        self.walks(h, 8)
        h.phone = 'here'
        self.walks(h, 40)
        self.assertEqual((h.w.mode, self.loud(h), h.made), ('off', [], []))

    def test_it_barks_after_the_ring(self):
        """Before that, he can't have reacted."""
        h = self.away(bark=4)
        self.walks(h, 30)
        self.assertEqual(h.made, [])
        self.walks(h, 8)
        self.assertEqual(h.made, ['warn'])

    def test_it_arms_itself(self):
        """With a warning in the message, but he may be asleep."""
        h = self.house()
        h.w.loud.on, h.power = True, (False, 80)
        h.run(70)
        h.phone = 'out'
        h.run(400)
        self.assertEqual((len(h.heard('not plugged in')), self.loud(h)), (1, []))


class Guide(Case):
    """/auto, from the first time to “off”."""

    def test_auto(self):
        h = House()
        self.addCleanup(h.close)
        file = h.home / 'state/phone.json'

        def asks(arg=''):
            h.order('auto', arg)
            h.run(1)
            return h.chat.said[-1][1]
        self.assertIn('tailscale.com/download', asks())
        h.phones = {'phone': [ADDRESS]}
        self.assertIn('phone doesn’t answer from this network', asks())
        h.phone = 'here'
        self.assertIn('Switch it on with the button', asks())
        self.assertFalse(file.exists() or h.w.him.phone)
        self.assertNotIn('By itself', h.w.status())
        missing = '/phone is set up', 'until then it rings as soon as you come in', '/phone is set up'
        for ready in (False, True):                                 # without the app ntfy no ring waits, and it says so
            h.w.loud.turn(ready)
            h.w.him.phone = None
            for words, said in zip(missing, (asks(), asks('on'), h.w.status()), strict=True):
                self.assertEqual(words in said, not ready, said)
        h.order('auto', 'on')
        h.run(1)
        self.assertIn('✅ On: I know you by phone', h.chat.said[-1][1])
        self.assertEqual(json.loads(file.read_text()), {**PHONE, 'addresses': [ADDRESS]})
        self.assertIn('By itself: on. phone is at home', h.w.status())
        self.assertIn('By itself: on', asks())
        h.order('auto', 'off')
        h.run(1)
        self.assertFalse(file.exists() or h.w.him.phone)
        h.w.him.looked('out')                                       # the answer to a question from before
        self.assertIsNone(h.w.him.out_at)
        h.router = ''                                               # he is in no network, or nobody can tell in which
        self.assertIn('doesn’t answer from this network', asks('on'))

    def test_two_devices(self):
        """A tablet that stays at home would be a bad sign, so he has to choose."""
        h = House()
        self.addCleanup(h.close)
        h.phones, h.phone = {'tablet': ['100.64.0.8'], 'phone': [ADDRESS]}, 'here'
        for arg, words in (('', '“/auto 1”: phone, “/auto 2”: tablet'), ('on', 'Which one do you always have'),
                           ('3', 'Which one do you always have'), ('1', 'I know you by phone')):
            h.order('auto', arg)
            h.run(1)
            self.assertIn(words, h.chat.said[-1][1])
        self.assertEqual(h.w.him.phone['addresses'], [ADDRESS])
        self.assertNotIn('so I can’t arm myself', h.chat.said[-1][1])
        h.lock = ('', None)                                         # a desktop that doesn't tell
        h.order('auto', '1')
        h.run(1)
        self.assertIn('so I can’t arm myself', h.chat.said[-1][1])

    def test_a_broken_file(self):
        """It is as if /auto had never been sent; the watch goes on."""
        h = House()
        self.addCleanup(h.close)
        for words in ('', '5', '[]', '{}', '{"name": "phone"}', 'rubbish'):
            (h.home / 'state/phone.json').write_text(words)
            self.assertIsNone(home.Him(h.w, h.home / 'state/phone.json').phone)


class Signs(stage.Case):
    """What Tailscale and the kernel say, in the form in which the real ones say it."""

    def setUp(self):
        super().setUp()
        self.set(mock.patch.object(home, 'CARDS', self.laptop.folder / 'net'))

    def phone(self, *answers):
        """Where is it? It answers one after the other by these ways, or not at all ('')."""
        for k, way in enumerate(answers, 1):
            (self.dir / f'answer{k}').write_text(f'pong from phone ({ADDRESS}) via {way} in 22ms\n' if way else '')
        (self.dir / 'n').write_text('0')
        self.has(ip=stage.PROGRAMS['ip'], tailscale=f'''n=$(($(/bin/cat {self.dir}/n) + 1)); echo $n > {self.dir}/n
[ -s {self.dir}/answer$n ] || {{ echo 'ping "{ADDRESS}" timed out'; echo 'no reply' >&2; exit 1; }}
/bin/cat {self.dir}/answer$n''')
        return home.look(ADDRESS, len(answers))

    def test_where_it_answers_from(self):
        lan, lan6, relay, far = '192.168.1.23:41641', '[2001:db8::5]:41641', 'DERP(fra)', '198.51.100.7:41641'
        for want, *answers in (('here', lan), ('here', lan6), ('out', relay), ('out', far), ('', ''),
                               ('here', relay, lan), ('here', '', far, lan6), ('out', '', '', relay), ('', '', '', ''),
                               ('out', '[2001:db8:1::5]:41641', '203.0.113.9:41641'),
                               ('out', '10.9.9.9:41641'),           # everything is next door through a VPN,
                               ('out', '10.8.8.8:41641'),           # through a modem in the laptop,
                               ('out', '172.17.0.5:41641'),         # and in a container
                               ('out', 'peer-relay(192.168.1.23:7777:vni:5)'), ('out', 'nonsense'),
                               ('out', '192.168.1.23')):
            with self.subTest(answers):
                self.assertEqual(self.phone(*answers), want)
        self.assertIn(f'tailscale ping --c=1 --until-direct=false --timeout=2s {ADDRESS}',
                      self.laptop.calls('tailscale'))

    def test_a_name_is_no_address(self):
        """Whatever a device is called: only the last word counts."""
        self.assertEqual(self.phone('192.168.1.23:41641 in 1ms, via DERP(fra)'), 'out')

    def test_router(self):
        self.has(ip=stage.PROGRAMS['ip'])
        self.assertEqual(home.router(), '02:00:00:00:00:01')
        for script in ('exit 1', 'echo "[]"', '[ "$2" = neigh ] || echo \'[{"dst":"default","dev":"wg0"}]\'',
                       '[ "$2" = neigh ] || echo \'[{"dst":"default","dev":"wlan0"}]\''):
            with self.subTest(script):
                self.has(ip=script)
                self.assertEqual(home.router(), '')

    def test_phones(self):
        """His own ones, switched on; no computers, and nobody else's."""
        def device(name, user=7, system='iOS', on=True):
            return {'DNSName': f'{name}.example.ts.net.', 'UserID': user, 'OS': system, 'Online': on,
                    'TailscaleIPs': [ADDRESS]}
        there = [device('phone'), device('old', on=False), device('desk', system='linux'), device('hers', user=8),
                 device('tablet', system='android')]
        for peers, names in (({f'k{k}': d for k, d in enumerate(there)}, ['phone', 'tablet']), (None, []), ({}, [])):
            said = json.dumps({'Self': {'UserID': 7}, 'Peer': peers})
            self.has(tailscale=f"echo '{said}'")
            self.assertEqual(sorted(home.phones()), names)
        for script in ('exit 1', 'echo rubbish', 'echo "[]"', "echo '{}'"):
            self.has(tailscale=script)
            self.assertEqual(home.phones(), {})
        self.has()
        self.assertEqual((home.phones(), home.look(ADDRESS, 2)), ({}, ''))

    def test_something_breaks(self):
        """A look that ends in a mistake is no answer, and the next one follows."""
        told, orders = [], mock.Mock()
        him = mock.Mock(app=mock.Mock(orders=orders, log=told.append))
        home.Him.ask(him, lambda: 1 / 0, told.append)
        stage.util.time.sleep(0.3)
        orders.put.call_args[0][0].data()
        self.assertIn('ZeroDivisionError', told[0])
        self.assertEqual(told[1:], [None])


if __name__ == '__main__':
    unittest.main()
