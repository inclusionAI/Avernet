from ..shopping.spec import ShoppingSpec

SEATS = {'elena': 'd1', 'darius': 'd2', 'wen': 'd3', 'tomas': 'd4'}
CREATOR = None
CAP_CENTS = 9200
SPEC = ShoppingSpec('reg_food_silent_side_deadline', 'food_order_dinner_silent_side_n4', 1,
                    SEATS, CREATOR, CAP_CENTS, 'Elena coordinates; three user representatives')
