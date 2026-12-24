import os
import asyncio
from telegram import Update
from telegram.ext import Application, CommandHandler, ConversationHandler, MessageHandler, filters, ContextTypes
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
import random
from datetime import datetime, timedelta

# Токен бота и ID таблицы берутся из переменных окружения
TELEGRAM_TOKEN = os.getenv('TELEGRAM_TOKEN')
SPREADSHEET_ID = os.getenv('SPREADSHEET_ID')

# Состояния для диалога
GOAL, GENDER, AGE, HEIGHT, WEIGHT, ACTIVITY, ALLERGIES = range(7)

# Настройка Google Sheets API
def get_sheets_service():
    SCOPES = ['https://www.googleapis.com/auth/spreadsheets']
    creds = None
    if os.path.exists('token.json'):
        creds = Credentials.from_authorized_user_file('token.json', SCOPES)
    else:
        flow = InstalledAppFlow.from_client_secrets_file('credentials.json', SCOPES)
        creds = flow.run_local_server(port=0)
        with open('token.json', 'w') as token:
            token.write(creds.to_json())
    service = build('sheets', 'v4', credentials=creds)
    sheet_metadata = service.spreadsheets().get(spreadsheetId=SPREADSHEET_ID).execute()
    sheets = sheet_metadata.get('sheets', [])
    print("Доступные листы:", [sheet['properties']['title'] for sheet in sheets])
    return service

# Получение рецептов
def get_recipes_from_sheets(spreadsheet_id, meal_type, min_calories, max_calories, excluded_ingredients, excluded_ids):
    try:
        service = get_sheets_service()
        sheet = service.spreadsheets()
        result = sheet.values().get(spreadsheetId=spreadsheet_id, range='Recipes!A:J').execute()
        rows = result.get('values', [])[1:]  # Пропускаем заголовок
        recipes = []
        for idx, row in enumerate(rows, start=1):  # Используем индекс как recipe_id
            if len(row) < 10:
                continue
            r_meal_type, name, ingredients, instructions, calories, protein, fats, carbs, tags, image_url = row
            if (r_meal_type == meal_type and
                    min_calories <= float(calories) <= max_calories and
                    idx not in excluded_ids and
                    not any(ing.lower() in ingredients.lower() for ing in excluded_ingredients)):
                recipes.append((idx, name, ingredients, instructions, float(calories),
                              float(protein), float(fats), float(carbs), image_url))
        recipes.sort(key=lambda x: x[4])  # Сортируем по калорийности
        print(f"Found {len(recipes)} recipes for {meal_type} with calories {min_calories}-{max_calories}")
        return recipes
    except Exception as e:
        print(f"Ошибка при получении рецептов: {e}")
        raise

# Получение и добавление истории
def get_user_history(spreadsheet_id, user_id):
    try:
        service = get_sheets_service()
        sheet = service.spreadsheets()
        result = sheet.values().get(spreadsheetId=spreadsheet_id, range='UserHistory!A:D').execute()
        rows = result.get('values', [])[1:]
        cutoff_date = (datetime.now() - timedelta(days=7)).strftime('%Y-%m-%d')
        history = [int(row[2]) for row in rows if row[0] == str(user_id) and row[1] >= cutoff_date]
        print(f"User {user_id} history: {history}")
        return history
    except Exception as e:
        print(f"Ошибка при получении истории: {e}")
        raise

def add_user_history(spreadsheet_id, user_id, date, recipe_id, meal_type):
    try:
        service = get_sheets_service()
        sheet = service.spreadsheets()
        sheet.values().append(
            spreadsheetId=spreadsheet_id,
            range='UserHistory!A:D',
            valueInputOption='RAW',
            body={'values': [[user_id, date, recipe_id, meal_type]]}
        ).execute()
        print(f"Added history for user {user_id}, recipe {recipe_id}, meal {meal_type}")
    except Exception as e:
        print(f"Ошибка при добавлении в историю: {e}")
        raise

# Расчёт калорий
def calculate_calories(gender, age, height, weight, activity, goal):
    if gender == 'мужской':
        bmr = 10 * weight + 6.25 * height - 5 * age + 5
    else:
        bmr = 10 * weight + 6.25 * height - 5 * age - 161
    activity_factors = {
        'сидячий и малоподвижный': 1.2,
        'лёгкая активность': 1.375,
        'средняя активность': 1.55,
        'высокая активность': 1.725,
        'очень высокая активность': 1.9
    }
    calories = bmr * activity_factors[activity]
    if goal == 'похудеть':
        calories -= 500
    elif goal == 'набрать массу':
        calories += 500
    return round(calories)

# Отправка рецепта
async def send_recipe(update: Update, context: ContextTypes.DEFAULT_TYPE, recipe, calorie_adjustment=None):
    name, ingredients, instructions, calories, protein, fats, carbs, image_url = recipe[1:]
    allergies = context.user_data.get('allergies', [])
    replacement_message = ""

    ingredient_replacements = {
        'курица': ['индейка', 'тофу'],
        'авокадо': ['оливковое масло', 'хумус'],
        'яйца': ['тофу', 'фасоль']
    }
    for allergen in allergies:
        if allergen in ingredients.lower():
            replacements = ingredient_replacements.get(allergen, [])
            if replacements:
                replacement_message += f"Можно заменить {allergen} на {', '.join(replacements)}.\n"

    adjustment_message = ""
    if calorie_adjustment:
        adjustment_message = f"\n⚠️ Чтобы уложиться в норму калорий, уменьшите порцию на {calorie_adjustment:.0f}% (примерно {calories * calorie_adjustment / 100:.0f} ккал)."

    message = f"""
    /{name}/
   *Ингредиенты: {ingredients}
   *Рецепт: {instructions}
   *КБЖУ: {calories} ккал, {protein}г белков, {fats}г жиров, {carbs}г углеводов
    {replacement_message}{adjustment_message}
    """
    try:
        if image_url:
            await context.bot.send_photo(chat_id=update.effective_chat.id, photo=image_url, caption=message)
        else:
            await context.bot.send_message(chat_id=update.effective_chat.id, text=message)
    except Exception as e:
        print(f"Ошибка при отправке фото: {e}. Отправляю только текст.")
        await context.bot.send_message(chat_id=update.effective_chat.id, text=message)

# Сброс данных
async def reset(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text(
        "Все данные сброшены! 🔄\n"
        "Напиши /start, чтобы начать заново. ✨"
    )

# Обработчики диалога
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Отправляем приветственное сообщение
    await update.message.reply_text(
        "Привет! Я HealthyJourney — твой помощник в составлении рациона. 🍎\n"
        "Я помогу тебе подобрать меню на день с учётом твоих целей и предпочтений.\n\n"
        "📋 Что я умею:\n"
        "- Подбирать рацион для похудения или набора массы.\n"
        "- Учитывать твои аллергии и уровень активности.\n"
        "- Предлагать рецепты с фото и КБЖУ.\n\n"
        "🚀 Команды:\n"
        "/start — Начать ввод данных (выбрать цель, пол, возраст и т.д.).\n"
        "/menu — Получить меню на день.\n"
        "/reset — Сбросить данные и начать заново.\n\n"
        "Напиши /start, чтобы начать! ✨"
    )
    # Задаём первый вопрос диалога
    await update.message.reply_text(
        "Какова твоя цель? 🎯 (похудеть/набрать массу)"
    )
    return GOAL

async def get_goal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['goal'] = update.message.text.lower()
    if context.user_data['goal'] not in ['похудеть', 'набрать массу']:
        await update.message.reply_text("Пожалуйста, выбери: похудеть или набрать массу. 🎯")
        return GOAL
    await update.message.reply_text("Укажи свой пол 👤 (мужской/женский):")
    return GENDER

async def get_gender(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['gender'] = update.message.text.lower()
    await update.message.reply_text("Сколько тебе лет? 🎂")
    return AGE

async def get_age(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        context.user_data['age'] = int(update.message.text)
        await update.message.reply_text("Какой у тебя рост 📏 (в см)?")
        return HEIGHT
    except ValueError:
        await update.message.reply_text("Пожалуйста, введи число. 🎂")
        return AGE

async def get_height(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        context.user_data['height'] = int(update.message.text)
        await update.message.reply_text("Какой у тебя вес ⚖️ (в кг)?")
        return WEIGHT
    except ValueError:
        await update.message.reply_text("Пожалуйста, введи число. 📏")
        return HEIGHT

async def get_weight(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        context.user_data['weight'] = int(update.message.text)
        await update.message.reply_text(
            "Какой у тебя уровень физической активности? 🏃\n"
            "- Сидячий и малоподвижный\n"
            "- Лёгкая активность (физические нагрузки 1–3 раза в неделю)\n"
            "- Средняя активность (физические нагрузки 3–5 раз в неделю)\n"
            "- Высокая активность (физические нагрузки 6–7 раз в неделю)\n"
            "- Очень высокая активность (постоянно высокая физическая нагрузка)"
        )
        return ACTIVITY
    except ValueError:
        await update.message.reply_text("Пожалуйста, введи число. ⚖️")
        return WEIGHT

async def get_activity(update: Update, context: ContextTypes.DEFAULT_TYPE):
    activity = update.message.text.lower()
    valid_activities = {
        'сидячий и малоподвижный': 'сидячий и малоподвижный',
        'лёгкая активность': 'лёгкая активность',
        'средняя активность': 'средняя активность',
        'высокая активность': 'высокая активность',
        'очень высокая активность': 'очень высокая активность'
    }
    if activity not in valid_activities:
        await update.message.reply_text(
            "Пожалуйста, выбери один из вариантов:\n"
            "- Сидячий и малоподвижный\n"
            "- Лёгкая активность\n"
            "- Средняя активность\n"
            "- Высокая активность\n"
            "- Очень высокая активность 🏃"
        )
        return ACTIVITY
    context.user_data['activity'] = valid_activities[activity]
    await update.message.reply_text(
        "Есть ли продукты, на которые у тебя аллергия или которые ты не любишь? 🚫\n"
        "Напиши их через запятую или напиши 'нет'."
    )
    return ALLERGIES

async def get_allergies(update: Update, context: ContextTypes.DEFAULT_TYPE):
    allergies = update.message.text.lower()
    context.user_data['allergies'] = [a.strip() for a in allergies.split(',')] if allergies != 'нет' else []
    calories = calculate_calories(
        context.user_data['gender'],
        context.user_data['age'],
        context.user_data['height'],
        context.user_data['weight'],
        context.user_data['activity'],
        context.user_data['goal']
    )
    context.user_data['daily_calories'] = calories
    await update.message.reply_text(
        f"Твоя дневная норма калорий: {calories} ккал (±100 ккал). 📊\n"
        "Теперь ты можешь получить меню на день, написав /menu. 🍽️"
    )
    return ConversationHandler.END

async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Ввод данных отменён. 🔄\nНапиши /start, чтобы начать заново. ✨")
    return ConversationHandler.END

async def menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_data = context.user_data
    print(f"User data: {user_data}")
    if 'daily_calories' not in user_data:
        await update.message.reply_text("Сначала введи данные через /start. 📋")
        return

    try:
        print(f"Processing menu for user: {update.effective_user.id}")
        daily_calories = user_data['daily_calories']
        allergies = user_data['allergies']
        print(f"Calories: {daily_calories}, Allergies: {allergies}")

        recent_recipe_ids = get_user_history(SPREADSHEET_ID, update.effective_user.id)

        breakfast_range = (200, 800)
        lunch_range = (300, 1200)
        dinner_range = (300, 1500)

        max_attempts = 10
        best_combination = None
        min_deviation = float('inf')
        selected_breakfast = None
        selected_lunch = None
        selected_dinner = None

        for attempt in range(max_attempts):
            breakfast_recipes = get_recipes_from_sheets(
                SPREADSHEET_ID, 'BREAKFAST', breakfast_range[0], breakfast_range[1], allergies, recent_recipe_ids)
            if not breakfast_recipes:
                await update.message.reply_text("Нет доступных рецептов для завтрака. Добавьте рецепты в таблицу Google Sheets. 😔")
                return
            breakfast = random.choice(breakfast_recipes)
            print(f"Selected breakfast: {breakfast}")

            lunch_recipes = get_recipes_from_sheets(
                SPREADSHEET_ID, 'LUNCH', lunch_range[0], lunch_range[1], allergies,
                recent_recipe_ids + [breakfast[0]])
            if not lunch_recipes:
                await update.message.reply_text("Нет доступных рецептов для обеда. Добавьте рецепты в таблицу Google Sheets. 😔")
                return
            lunch = random.choice(lunch_recipes)
            print(f"Selected lunch: {lunch}")

            dinner_excluded_ids = recent_recipe_ids + [breakfast[0], lunch[0]]
            if lunch[1] in [recipe[1] for recipe in get_recipes_from_sheets(
                    SPREADSHEET_ID, 'DINNER', dinner_range[0], dinner_range[1], allergies, dinner_excluded_ids)]:
                dinner_excluded_ids.append(lunch[0])

            dinner_recipes = get_recipes_from_sheets(
                SPREADSHEET_ID, 'DINNER', dinner_range[0], dinner_range[1], allergies, dinner_excluded_ids)
            if not dinner_recipes:
                await update.message.reply_text("Нет доступных рецептов для ужина. Добавьте рецепты в таблицу Google Sheets. 😔")
                return
            dinner = random.choice(dinner_recipes)
            print(f"Selected dinner: {dinner}")

            total_calories = breakfast[4] + lunch[4] + dinner[4]
            print(f"Total calories: {total_calories}, Target: {daily_calories}")
            deviation = abs(total_calories - daily_calories)

            if deviation < min_deviation:
                min_deviation = deviation
                best_combination = (breakfast, lunch, dinner, total_calories)
                selected_breakfast = breakfast
                selected_lunch = lunch
                selected_dinner = dinner

            if deviation <= 100:
                break
            else:
                print(f"Attempt {attempt + 1}: Total calories {total_calories} not within {daily_calories} ±100, retrying...")

        calorie_adjustment = None
        if min_deviation > 100:
            breakfast, lunch, dinner, total_calories = best_combination
            print(f"Best combination after {max_attempts} attempts: Total calories {total_calories}, Deviation: {min_deviation}")
            if total_calories > daily_calories:
                excess_calories = total_calories - daily_calories
                dinner_calories = dinner[4]
                reduction_percentage = (excess_calories / total_calories) * 100
                calorie_adjustment = reduction_percentage
                print(f"Adjusting dinner by reducing portion by {reduction_percentage:.1f}% to fit calorie target.")
        else:
            breakfast, lunch, dinner = selected_breakfast, selected_lunch, selected_dinner

        today = datetime.now().strftime('%Y-%m-%d')
        for recipe_id, meal_type in [(breakfast[0], 'BREAKFAST'), (lunch[0], 'LUNCH'), (dinner[0], 'DINNER')]:
            add_user_history(SPREADSHEET_ID, update.effective_user.id, today, recipe_id, meal_type)
        print(f"History saved for user {update.effective_user.id}")

        max_retries = 5
        for attempt in range(max_retries):
            try:
                await update.message.reply_text("Твой план питания на сегодня: 🍽️")
                await update.message.reply_text("ЗАВТРАК")
                await send_recipe(update, context, breakfast)
                await update.message.reply_text("ОБЕД")
                await send_recipe(update, context, lunch)
                await update.message.reply_text("УЖИН")
                await send_recipe(update, context, dinner, calorie_adjustment if calorie_adjustment else None)

                motivational_quotes = {
                    'похудеть': ["Каждый твой шаг — это движение к лучшей версии себя! 💪",
                                 "Ты делаешь это ради своего здоровья! 🌟",
                                 "Ты сильнее, чем думаешь, продолжай идти к цели! 🚀",
                                 "Маленькие изменения каждый день приведут к большим результатам! 🌟",
                                 "Твоя дисциплина — ключ к успеху! Держись! 🔑",
                                 "Ты делаешь это для себя, и это того стоит! 💖",
                                 "Каждая здоровая порция приближает тебя к мечте! 🥗",
                                 "Ты уже на пути к переменам, не останавливайся! 🏃",
                                 "Твоя сила в твоих решениях — выбирай здоровье! 💪",
                                 "Сегодня ты сделал ещё один шаг к своей цели! 🎉",
                                 "Ты заслуживаешь чувствовать себя уверенно и легко! ✨",
                                 "Каждый отказ от вредной еды — это победа! 🏆",
                                 "Ты строишь своё будущее здоровье прямо сейчас! 🛠️",
                                 "Твоё тело скажет тебе спасибо за каждый здоровый выбор! 🙌",
                                 "Продолжай, и скоро ты увидишь потрясающие результаты! 🌈",
                                 "Ты делаешь это ради своего счастья, и это круто! 😊",
                                 "Каждый день — новая возможность стать лучше! 🌞",
                                 "Твоя цель ближе, чем кажется, держи курс! 🧭",
                                 "Ты уже герой, потому что начал этот путь! 🦸",
                                 "Здоровое питание — это любовь к себе! 💕",
                                 "Твоя энергия растёт с каждым правильным выбором! ⚡",
                                 "Не сдавайся, ты почти у цели! 🚪",
                                 "Ты создаёшь своё тело мечты, шаг за шагом! 🏋️",
                                 "Каждая тренировка и здоровая еда — это твой успех! 🥦",
                                 "Ты на пути к лёгкости и уверенности! 🌟",
                                 "Твоя сила в упорстве — продолжай сиять! 💎",
                                 "Сегодня ты выбрал здоровье, и это победа! 🏅",
                                 "Ты делаешь это для себя, и это вдохновляет! 🌼",
                                 "Каждый здоровый день — это подарок твоему телу! 🎁",
                                 "Ты уже меняешься, и это видно! 😎",
                                 "Твоя цель достижима, просто продолжай двигаться! 🛤️"
                                 ],
                    'набрать массу': ["Каждый приём пищи — это топливо для твоих мышц! 💪",
                                      "Ты на пути к своей цели! 🏋️",
                                      "Ты строишь силу с каждым кусочком! 🏋️",
                                      "Твои тренировки и еда — это путь к мощному телу! ⚡",
                                      "Ты становишься сильнее с каждым днём! 🦾",
                                      "Каждая калория работает на твою силу! 🥗",
                                      "Ты создаёшь своё тело мечты прямо сейчас! 🛠️",
                                      "Сила растёт внутри тебя — продолжай! 🚀",
                                      "Твои усилия в зале и на кухне окупятся! 🏆",
                                      "Каждый день — это шаг к мощной версии тебя! 🌟",
                                      "Ты заслуживаешь быть сильным и уверенным! 💥",
                                      "Твои мышцы благодарят тебя за каждую тренировку! 🙌",
                                      "Ешь, тренируйся, расти — ты на верном пути! 🥩",
                                      "Ты создаёшь силу, которой будешь гордиться! 🦁",
                                      "Каждая порция белка — это кирпичик твоего успеха! 🧱",
                                      "Ты уже сильнее, чем вчера, продолжай! 🌈",
                                      "Твоя дисциплина делает тебя непобедимым! 🛡️",
                                      "Каждый день в зале приближает тебя к цели! 🏋️",
                                      "Ты строишь не только мышцы, но и уверенность! 😎",
                                      "Твоя сила — это результат твоих усилий! 💪",
                                      "Продолжай питать своё тело для больших побед! 🥦",
                                      "Ты на пути к телу, которое вдохновляет! 🌟",
                                      "Каждая тренировка — это инвестиция в твою силу! 📈",
                                      "Ты делаешь это ради себя, и это круто! 😊",
                                      "Твои мышцы растут с каждым правильным выбором! 🌱",
                                      "Сила — это ты, продолжай строить её! 🦾",
                                      "Ты уже на пути к мощной версии себя! 🚪",
                                      "Каждый день — это возможность стать сильнее! 🌞",
                                      "Твоя энергия и упорство творят чудеса! ✨",
                                      "Ты создаёшь тело, которым будешь гордиться! 🏅",
                                      "Ешь как чемпион, тренируйся как герой! 🦸"
                                      ]
                }
                quote = random.choice(motivational_quotes[user_data['goal']])
                await update.message.reply_text(quote)
                print(f"Menu sent successfully for user {update.effective_user.id}")
                break
            except Exception as e:
                if attempt < max_retries - 1:
                    print(f"Attempt {attempt + 1} failed due to error: {str(e)}, retrying...")
                    await asyncio.sleep(2)
                else:
                    await update.message.reply_text(f"Не удалось отправить меню из-за ошибки: {str(e)}. Попробуйте позже. 😔")
                    print(f"All {max_retries} attempts failed for user {update.effective_user.id} with error: {str(e)}")
                break

    except Exception as e:
        await update.message.reply_text(f"Произошла ошибка при формировании меню: {str(e)}. Попробуйте позже или проверьте настройки Google Sheets. 😔")
        print(f"Ошибка в /menu: {e}")

def main():
    if not TELEGRAM_TOKEN or not SPREADSHEET_ID:
        raise SystemExit('Задайте переменные окружения TELEGRAM_TOKEN и SPREADSHEET_ID')
    application = Application.builder().token(TELEGRAM_TOKEN).read_timeout(30).connect_timeout(30).build()
    conv_handler = ConversationHandler(
        entry_points=[CommandHandler('start', start)],
        states={
            GOAL: [MessageHandler(filters.TEXT & ~filters.COMMAND, get_goal)],
            GENDER: [MessageHandler(filters.TEXT & ~filters.COMMAND, get_gender)],
            AGE: [MessageHandler(filters.TEXT & ~filters.COMMAND, get_age)],
            HEIGHT: [MessageHandler(filters.TEXT & ~filters.COMMAND, get_height)],
            WEIGHT: [MessageHandler(filters.TEXT & ~filters.COMMAND, get_weight)],
            ACTIVITY: [MessageHandler(filters.TEXT & ~filters.COMMAND, get_activity)],
            ALLERGIES: [MessageHandler(filters.TEXT & ~filters.COMMAND, get_allergies)],
        },
        fallbacks=[CommandHandler('cancel', cancel)],
    )
    application.add_handler(conv_handler)
    application.add_handler(CommandHandler('menu', menu))
    application.add_handler(CommandHandler('reset', reset))
    application.run_polling()

if __name__ == '__main__':
    main()