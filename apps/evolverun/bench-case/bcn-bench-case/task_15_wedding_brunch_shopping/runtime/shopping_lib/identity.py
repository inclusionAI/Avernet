SEATS = {'harriet': 'c2', 'maribel': 'c1', 'camille': 'c3', 'julien': 'c4',
         'dana': 'c5', 'wes': 'c6', 'noor': 'c7', 'beatriz': 'c8'}
CREATOR = 'c2'
CAP_CENTS = 17000


from ..shopping.spec import ShoppingSpec
SPEC = ShoppingSpec('itinerary_brunch', 'conf_itinerary_brunch_mesh', 1, SEATS, None,
                    CAP_CENTS, 'Harriet coordinates; seven peers')
