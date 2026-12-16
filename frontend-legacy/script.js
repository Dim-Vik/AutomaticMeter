
const API_URL = "http://127.0.0.1:8000";

// Додавання нового показника
document.getElementById("readingForm").addEventListener("submit", async function(event) {
    event.preventDefault();

    const value = Number(document.getElementById("meterValue").value);
    const message = document.getElementById("message");

    try {
        const response = await fetch(`${API_URL}/api/readings`, {
            method: "POST",
            headers: {
                "Content-Type": "application/json"
            },
            body: JSON.stringify({
                meter_id: 1,
                value: value,
                unit: "kWh",
                source: "frontend"
            })
        });

        const data = await response.json();

        if (!response.ok) {
            throw new Error(data.detail || "Помилка збереження");
        }

        message.textContent = "Показник успішно збережено!";
        message.style.color = "#2dd4bf";

        document.getElementById("meterValue").value = "";

        await loadSummary();
        await loadReadings();

    } catch (error) {
        message.textContent = "Помилка: " + error.message;
        message.style.color = "#ff6464";
    }
});


// Отримання статистики
async function loadSummary() {
    try {
        const response = await fetch(`${API_URL}/api/summary`);

        if (!response.ok) {
            throw new Error("Не вдалося отримати статистику");
        }

        const data = await response.json();

        document.getElementById("previous").textContent = data.previous;
        document.getElementById("current").textContent = data.current;
        document.getElementById("consumption").textContent =
            data.consumption + " kWh";
        document.getElementById("cost").textContent =
            data.cost + " грн";

    } catch (error) {
        console.error(error);
    }
}


// Отримання історії
async function loadReadings() {
    try {
        const response = await fetch(`${API_URL}/api/readings`);

        if (!response.ok) {
            throw new Error("Не вдалося отримати історію");
        }

        const readings = await response.json();

        const history = document.getElementById("history");

        history.innerHTML = `
            <table>
                <tr>
                    <th>Показник</th>
                    <th>Одиниця</th>
                    <th>Дата</th>
                </tr>

                ${readings.map(item => `
                    <tr>
                        <td>${item.value}</td>
                        <td>${item.unit}</td>
                        <td>${item.created_at}</td>
                    </tr>
                `).join("")}
            </table>
        `;

    } catch (error) {
        console.error(error);
    }
}


// Завантаження даних при відкритті сторінки
loadSummary();
loadReadings();
