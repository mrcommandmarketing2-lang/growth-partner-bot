import logging
from http.server import BaseHTTPRequestHandler, HTTPServer
import threading
import gspread
from google.oauth2.service_account import Credentials
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ApplicationBuilder, CommandHandler, CallbackQueryHandler, MessageHandler, filters, ContextTypes
from apscheduler.schedulers.asyncio import AsyncIOScheduler
import json
import os
import random
from datetime import datetime
import re

# Configuración de logs
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Configuración
TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "8546097125:AAHX0RVGaA5yDq7QuOqIl87MvJg7SftD6i4")
SHEET_URL = "https://docs.google.com/spreadsheets/d/10NqJuuQtLyoF7qMSb6v8bLPTHclJFRMy4dd2hkMAZI8/edit?usp=sharing"
GOOGLE_CREDENTIALS_JSON = os.environ.get("GOOGLE_CREDENTIALS_JSON")

# Guardar las credenciales de Google en un archivo temporal si se proporcionan como JSON
if GOOGLE_CREDENTIALS_JSON:
    with open("credentials.json", "w") as f:
        f.write(GOOGLE_CREDENTIALS_JSON)
    CREDENTIALS_FILE = "credentials.json"
else:
    CREDENTIALS_FILE = "/home/ubuntu/credentials.json" # Fallback para desarrollo local

class HealthCheckHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/html")
        self.end_headers()
        self.wfile.write(bytes("<html><head><title>Bot Health Check</title></head><body><p>Bot is alive!</p></body></html>", "utf-8"))

def run_health_check_server():
    server_address = ("0.0.0.0", int(os.environ.get("PORT", 8080)))
    httpd = HTTPServer(server_address, HealthCheckHandler)
    logger.info(f"Health check server running on port {server_address[1]}")
    httpd.serve_forever()

class GrowthPartnerBot:
    def __init__(self):
        self.gc = None
        self.sheet = None
        self.scheduler = AsyncIOScheduler()
        self.user_chat_id = None
        self.waiting_for_note = {} # {chat_id: row_index}
        self.last_sent_row = {} # {chat_id: row_index}

    def connect(self):
        try:
            creds = Credentials.from_service_account_file(CREDENTIALS_FILE, scopes=["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive"])
            self.gc = gspread.authorize(creds)
            self.sheet = self.gc.open_by_url(SHEET_URL).get_worksheet(0)
            return True
        except Exception as e:
            logger.error(f"Error conexión: {e}")
            return False

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        self.user_chat_id = update.effective_chat.id
        await update.message.reply_text("🚀 ¡Asistente Growth Partner Activo!\n\nTe enviaré tus leads cada día a las 9:00 AM. \n\nEscribe /proximo para recibir el primero ahora mismo.\nEscribe /stats para ver tus estadísticas.")
        if not self.scheduler.running:
            self.scheduler.add_job(self.send_lead_scheduled, 'cron', hour=9, minute=0, args=[context.application])
            self.scheduler.add_job(self.send_daily_report, 'cron', hour=20, minute=0, args=[context.application])
            self.scheduler.add_job(self.send_weekly_report, 'cron', day_of_week='sat', hour=10, minute=0, args=[context.application])
            self.scheduler.start()

    async def send_lead_scheduled(self, application):
        if self.user_chat_id:
            await self.send_lead_logic(application.bot, self.user_chat_id)

    async def proximo_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        chat_id = update.effective_chat.id
        self.user_chat_id = chat_id
        await self.send_lead_logic(context.bot, chat_id)

    async def send_lead_logic(self, bot, chat_id, skip_row=None):
        try:
            if not self.connect():
                await bot.send_message(chat_id, "❌ Error: No puedo conectar con el Google Sheet. Revisa los permisos.")
                return

            all_rows = self.sheet.get_all_values()
            lead = None
            
            for i, row in enumerate(all_rows[1:], start=2):
                if skip_row and i <= skip_row:
                    continue
                if len(row) > 1 and row[1].strip():
                    estado = row[7] if len(row) > 7 else ""
                    if not estado.strip() or estado.lower() == "sin contactar":
                        lead = {
                            'empresa': row[1],
                            'rubro': row[2] if len(row) > 2 else "N/A",
                            'telefono': row[3] if len(row) > 3 else "N/A",
                            'prioridad': row[6] if len(row) > 6 else "🔴 ALTA",
                            'row': i
                        }
                        break

            if lead:
                self.last_sent_row[chat_id] = lead['row']
                
                text = (
                    "📞 **LLAMAR AHORA**\n\n"
                    f"🏢 Empresa: `{lead['empresa']}`\n"
                    f"💼 Rubro: `{lead['rubro']}`\n"
                    f"📱 Teléfono: `{lead['telefono']}`\n"
                    f"🔥 Prioridad: {lead['prioridad']}\n\n"
                    "💡 _Toca el nombre o el número para copiarlo al instante._\n\n"
                    "¿Qué pasó en la llamada?"
                )
                
                keyboard = [
                    [InlineKeyboardButton("✅ Interesado", callback_data=f"set_{lead['row']}_Interesado")],
                    [InlineKeyboardButton("⏳ Reintentar", callback_data=f"set_{lead['row']}_Reintentar")],
                    [InlineKeyboardButton("❌ Rechazado", callback_data=f"set_{lead['row']}_Rechazado")],
                    [InlineKeyboardButton("⏩ Siguiente Lead ⏩", callback_data=f"skip_{lead['row']}")]
                ]
                await bot.send_message(chat_id, text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='Markdown')
            else:
                await bot.send_message(chat_id, "✅ ¡No hay más leads pendientes en el Google Sheet!")
        except Exception as e:
            logger.error(f"Error en send_lead_logic: {e}")
            await bot.send_message(chat_id, f"❌ Error interno al procesar el lead: {e}")

    async def handle_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        query = update.callback_query
        await query.answer()
        data = query.data
        chat_id = query.message.chat_id
        
        try:
            if data.startswith("skip_"):
                current_row = int(data.split("_")[1])
                await query.edit_message_text("⏩ Saltando lead...")
                await self.send_lead_logic(context.bot, chat_id, skip_row=current_row)
                return

            if data == "next":
                last_row = self.last_sent_row.get(chat_id, 0)
                await self.send_lead_logic(context.bot, chat_id, skip_row=last_row)
                return

            parts = data.split("_")
            row = int(parts[1])
            status = parts[2]

            if self.connect():
                self.sheet.update_cell(row, 8, status)
                self.sheet.update_cell(row, 9, datetime.now().strftime("%d/%m/%Y %H:%M"))
                
                msgs = ["¡Excelente! Cada 'sí' está más cerca. 🔥", "¡Esa es la actitud! 🚀", "¡No pares! 💪"] if status == "Interesado" else ["No pasa nada, el siguiente es el bueno. 🎯", "¡Ánimo! ⚡"]
                
                self.waiting_for_note[chat_id] = row
                keyboard = [[InlineKeyboardButton("⏩ Saltar Nota y Siguiente Lead ⏩", callback_data="next")]]
                await query.edit_message_text(f"✅ Estado actualizado a: {status}\n\n{random.choice(msgs)}\n\n📝 **¿Quieres añadir una nota sobre esta llamada?** Escríbela ahora o dale al botón para continuar.", reply_markup=InlineKeyboardMarkup(keyboard))
        except Exception as e:
            logger.error(f"Error en handle_callback: {e}")
            await context.bot.send_message(chat_id, f"❌ Error al procesar el botón: {e}")

    async def handle_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        chat_id = update.effective_chat.id
        try:
            if chat_id in self.waiting_for_note:
                row = self.waiting_for_note.pop(chat_id)
                note = update.message.text
                if self.connect():
                    self.sheet.update_cell(row, 10, note)
                    await update.message.reply_text(f"📝 Nota guardada en el CRM: *{note}*", parse_mode='Markdown')
                    await self.send_lead_logic(context.bot, chat_id, skip_row=row)
            else:
                await update.message.reply_text("Usa /proximo para recibir un lead o /stats para ver tus estadísticas.")
        except Exception as e:
            logger.error(f"Error en handle_message: {e}")
            await update.message.reply_text(f"❌ Error al guardar la nota: {e}")

    async def get_stats(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        try:
            if not self.connect():
                await update.message.reply_text("❌ Error de conexión con el CRM.")
                return
            all_rows = self.sheet.get_all_values()
            total_contacted = 0
            today_contacted = 0
            today_str = datetime.now().strftime("%d/%m/%Y")
            for row in all_rows[1:]:
                estado = row[7] if len(row) > 7 else ""
                fecha = row[8] if len(row) > 8 else ""
                if estado.strip() and estado.lower() != "sin contactar":
                    total_contacted += 1
                    if today_str in fecha: today_contacted += 1
            msg = (f"📊 **ESTADÍSTICAS GROWTH PARTNER**\n\n📞 Llamadas hoy: {today_contacted} / 20\n📅 Total contactados: {total_contacted}\n🎯 Objetivo Mensual: {total_contacted} / 400\n\n")
            msg += "🔥 ¡OBJETIVO DIARIO CUMPLIDO! 🔥" if today_contacted >= 20 else f"💪 Te faltan {20 - today_contacted} llamadas para el objetivo de hoy."
            await update.message.reply_text(msg, parse_mode='Markdown')
        except Exception as e:
            logger.error(f"Error en get_stats: {e}")
            await update.message.reply_text(f"❌ Error al obtener estadísticas: {e}")

    async def send_daily_report(self, application):
        if self.user_chat_id:
            await application.bot.send_message(self.user_chat_id, "📊 **REPORTE DIARIO (20:00 HS)**\n\n¡Buen trabajo hoy! Revisa tus estadísticas con /stats.")

    async def send_weekly_report(self, application):
        if self.user_chat_id:
            await application.bot.send_message(self.user_chat_id, "📅 **REPORTE SEMANAL**\n\n¡Has tenido una gran semana! Revisa tu Google Sheet para ver el detalle de tus cierres. 🚀")

if __name__ == '__main__':
    # Iniciar el servidor de health check en un hilo separado
    health_thread = threading.Thread(target=run_health_check_server)
    health_thread.start()

    bot_logic = GrowthPartnerBot()
    app = ApplicationBuilder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", bot_logic.start))
    app.add_handler(CommandHandler("proximo", bot_logic.proximo_command))
    app.add_handler(CommandHandler("stats", bot_logic.get_stats))
    app.add_handler(CallbackQueryHandler(bot_logic.handle_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, bot_logic.handle_message))
    app.run_polling()
